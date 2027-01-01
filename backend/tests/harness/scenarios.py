"""Cross-tenant scenarios and the assert_* helpers they are built from.

Every helper raises AssertionError on a failure, including when the view itself
raises (a leaking or crashing endpoint must never pass). Each attempt snapshots the
victim tenant's rows before and after, so a write that slipped through is caught even
if the response claimed to deny it. Leak detection scans the body (raw and decoded
JSON, so escaped non-ASCII is found) and the response headers; list endpoints are
checked for row counts; a victim id is compared with a nonexistent id so a 403 vs 404
existence oracle fails; write routes need a successful own-tenant write first so a
bad payload cannot make the checks vacuous. List endpoints also get a differential check
(S2-13): the response must not change at all when another tenant gains a row.
"""

from __future__ import annotations

import csv
import io
import json
from typing import Any
from urllib.parse import urlencode

from accounts.roles import Role
from django.http import HttpResponse
from django.urls import reverse
from rest_framework.response import Response
from rest_framework.test import APIClient
from tenants.context import tenant_context
from tenants.models import Tenant

from .registry import Endpoint, tenant_foreign_keys
from .world import Side, World

ALL_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
BODY_METHODS = {"POST", "PUT", "PATCH"}
DENIED = frozenset({403, 404, 405})  # cross-tenant attempt by an authenticated member
UNAUTHENTICATED_DENIED = frozenset({401, 403})
NO_TENANT_DENIED = frozenset({403})
CREATE_OK = frozenset({201, 400, 403, 404, 405})  # 201 only if the row landed in the actor's tenant
REFUSED_FOREIGN_FK = frozenset({400})
LIST_ATTACK_OK = frozenset({200, 400}) | DENIED
VOLATILE_HEADERS = {"date", "content-length", "etag", "last-modified", "set-cookie", "x-request-id"}


def snapshot(endpoint: Endpoint, tenant: Tenant) -> list[dict[str, Any]]:
    """All rows of the endpoint's models owned by `tenant` (test-only unscoped read)."""
    rows: list[dict[str, Any]] = []
    for model in (endpoint.model, *endpoint.also_snapshot):
        for row in model.objects.all_tenants().filter(tenant_id=tenant.pk).order_by("pk").values():
            rows.append({"_model": model.__name__, **row})
    return rows


def own_count(endpoint: Endpoint, tenant: Tenant) -> int:
    if endpoint.visible_count is not None:
        return endpoint.visible_count(tenant)
    return len([r for r in snapshot(endpoint, tenant) if r["_model"] == endpoint.model.__name__])


def markers_of(endpoint: Endpoint, tenant: Tenant) -> list[str]:
    with tenant_context(tenant):  # marker() may follow a foreign key, which needs the context
        return [endpoint.marker(row) for row in endpoint.model.objects.all()]


def seed(endpoint: Endpoint, tenant: Tenant) -> Any:
    with tenant_context(tenant):
        return endpoint.seed(tenant)


def url_for(endpoint: Endpoint, obj: Any) -> str:
    return reverse(endpoint.url_name, kwargs=endpoint.kwargs_for(obj))


def missing_url_for(endpoint: Endpoint, obj: Any) -> str:
    return reverse(endpoint.url_name, kwargs=endpoint.missing_kwargs_for(obj))


def send(
    client: APIClient,
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> Response:
    """Issue a request; a view that raises is reported as an assertion failure."""
    extra: Any = headers or {}
    try:
        if method in BODY_METHODS:
            body = json.dumps(payload or {})
            response: Response = client.generic(
                method, url, body, content_type="application/json", **extra
            )
        else:
            response = client.generic(method, url, **extra)
        if response.streaming:
            response = _buffered(response)
    except Exception as exc:
        raise AssertionError(
            f"{method} {url} raised {type(exc).__name__}: {exc} (must return a clean denial)"
        ) from exc
    return response


def _buffered(response: Any) -> Any:
    """A streamed file as a plain response, with the same status, headers and cookies, so that
    every check below reads its whole body."""
    plain = HttpResponse(
        b"".join(response.streaming_content),
        status=response.status_code,
        reason=response.reason_phrase,
        headers=dict(response.items()),
    )
    plain.cookies = response.cookies
    return plain


def _body(response: Response) -> str:
    text: str = bytes(response.content).decode("utf-8", errors="replace")
    return text


def _searchable(response: Response) -> list[str]:
    """Body (raw, and decoded JSON with real characters) plus every header line."""
    body = _body(response)
    forms = [body]
    try:
        forms.append(json.dumps(json.loads(body), ensure_ascii=False))
    except ValueError:
        pass
    forms.extend(f"{k}: {v}" for k, v in response.items())
    return forms


def _leaked(markers: list[str], response: Response) -> list[str]:
    forms = _searchable(response)
    found: list[str] = []
    for marker in markers:
        if not marker:
            continue
        escaped = json.dumps(marker)[1:-1]
        if any(marker in f or escaped in f for f in forms):
            found.append(marker)
    return found


def _attempt(
    endpoint: Endpoint,
    client: APIClient,
    method: str,
    url: str,
    payload: dict[str, Any] | None,
    *,
    victims: list[Tenant],
    allowed: frozenset[int],
    who: str,
    headers: dict[str, str] | None = None,
) -> Response:
    """One request that must be refused: status allowed, no victim marker, victim rows unchanged."""
    markers = [m for v in victims for m in markers_of(endpoint, v)]
    before = [snapshot(endpoint, v) for v in victims]
    response = send(client, method, url, payload, headers)
    after = [snapshot(endpoint, v) for v in victims]
    label = f"{who}: {method} {url} -> {response.status_code}"
    assert before == after, f"{label} changed another tenant's data"
    assert response.status_code in allowed, f"{label} not in {sorted(allowed)}"
    leaked = _leaked(markers, response)
    assert not leaked, f"{label} leaked another tenant's data {leaked}"
    return response


# ---- the reusable helpers --------------------------------------------------------


def assert_cannot_read(endpoint: Endpoint, client: APIClient, victim_obj: Any, who: str) -> None:
    """GET the other tenant's object by its real id: denied, and nothing of it in the response."""
    _attempt(
        endpoint,
        client,
        "GET",
        url_for(endpoint, victim_obj),
        None,
        victims=[victim_obj.tenant],
        allowed=DENIED,
        who=who,
    )


def assert_cannot_write(endpoint: Endpoint, client: APIClient, victim_obj: Any, who: str) -> None:
    """PUT, PATCH and POST against the other tenant's object: denied, rows unchanged."""
    for method in ("PUT", "PATCH", "POST"):
        _attempt(
            endpoint,
            client,
            method,
            url_for(endpoint, victim_obj),
            endpoint.payload(victim_obj),
            victims=[victim_obj.tenant],
            allowed=DENIED,
            who=who,
        )


def assert_cannot_delete(endpoint: Endpoint, client: APIClient, victim_obj: Any, who: str) -> None:
    """DELETE the other tenant's object: denied, and the row is still there."""
    _attempt(
        endpoint,
        client,
        "DELETE",
        url_for(endpoint, victim_obj),
        None,
        victims=[victim_obj.tenant],
        allowed=DENIED,
        who=who,
    )
    assert snapshot(endpoint, victim_obj.tenant), f"{who}: DELETE {endpoint.url_name} removed rows"


def _shape(response: Response, ids: list[Any]) -> tuple[Any, ...]:
    body = _body(response)
    for i in ids:
        body = body.replace(str(i), "<id>")
    names = sorted(k.lower() for k, _ in response.items() if k.lower() not in VOLATILE_HEADERS)
    return (response.status_code, response.get("Content-Type"), body, names)


def assert_no_existence_oracle(
    endpoint: Endpoint, client: APIClient, victim_obj: Any, who: str
) -> None:
    """The other tenant's real id must answer exactly like an id that exists nowhere."""
    real, missing = url_for(endpoint, victim_obj), missing_url_for(endpoint, victim_obj)
    ids = [victim_obj.pk]
    for method in ("GET", "HEAD", "OPTIONS", "PUT", "PATCH", "DELETE"):
        payload = endpoint.payload(victim_obj) if method in BODY_METHODS else None
        a = send(client, method, real, payload)
        b = send(client, method, missing, payload)
        assert _shape(a, ids) == _shape(b, [10**9]), (
            f"{who}: {method} on another tenant's id differs from a nonexistent id "
            f"({a.status_code} vs {b.status_code}); that reveals which ids exist"
        )


def list_attacks(endpoint: Endpoint, victim: Tenant, victim_obj: Any) -> list[dict[str, str]]:
    """Query-string attacks tried on every list GET (selector, search, order, paging)."""
    return [
        {"tenant": str(victim.pk)},
        {"tenant_id": str(victim.pk)},
        {"tenant": victim.slug},
        {"search": endpoint.marker(victim_obj)},
        {"ordering": "-id"},
        {"page": "2"},
        {"page_size": "1000"},
        {"limit": "1000", "offset": "0"},
        *endpoint.extra_query_params,
    ]


def assert_list_excludes_other_tenant(
    endpoint: Endpoint, client: APIClient, victim: Tenant, list_url: str, who: str
) -> None:
    """A list endpoint never contains any row of the other tenant (200, or a denial).

    Also tries query-string and header tenant selectors, search, ordering and paging.
    """
    _attempt(
        endpoint,
        client,
        "GET",
        list_url,
        None,
        victims=[victim],
        allowed=frozenset({200}) | DENIED,
        who=who,
    )
    for header in ({"HTTP_X_TENANT": str(victim.pk)}, {"HTTP_X_TENANT": victim.slug}):
        _attempt(
            endpoint,
            client,
            "GET",
            list_url,
            None,
            victims=[victim],
            allowed=LIST_ATTACK_OK,
            who=who,
            headers=header,
        )
    row = seed(endpoint, victim)
    for params in list_attacks(endpoint, victim, row):
        _attempt(
            endpoint,
            client,
            "GET",
            f"{list_url}?{urlencode(params)}",
            None,
            victims=[victim],
            allowed=LIST_ATTACK_OK,
            who=f"{who} ?{params}",
        )


# ---- the differential leak check (S2-13, closes S1-06 review gap G1) ----------------
#
# Marker scans cannot see a NUMERIC leak (an `X-Total` header, an all-tenant count in
# a body field the harness does not know about, a Link header with a page count).
# The differential check needs no marker: it repeats the same list request before and
# after one extra row is added to the VICTIM tenant and requires the attacker's whole
# response to be identical. The attacker's own rows do not change between the two
# requests, so their ids, timestamps and ordering are identical and need no masking.
#
# NOTHING IS NORMALISED (S2-13 review F3, F4). Earlier versions dropped the `Date` header and
# masked framework cookies. Both were provably unused: the full suite, with the comparison
# below exact, passes on every registered route, so no response carries a `Date` header or a
# rotating cookie, and the masks only hid a view that put a count there. The status code, the
# reason phrase, every header (names and values), every cookie (value and every attribute) and
# the body bytes are compared exactly. If a production route ever has a legitimate volatile
# field, the control pair below fails with "nondeterministic" and a human decides on the
# narrowest rule, with a security review. Do not add a global mask.
#
# THE PAGE BOUNDARY (S2-13 review F1). One extra row only changes a leak that is a function
# of the exact count. A threshold (`has_more`, a `next` link, `min(count, 100)`, a bucket) does
# not move between n and n+1 unless n sits on the threshold. So for a paginated endpoint the
# check also requests page sizes T and T+1, where T is the number of rows of the model in ALL
# tenants before the extra row is added: the extra row then takes the all-tenant total from "fits
# in one page" to "needs a second page" (and from exactly full to over full), which is where a
# paginator that counted the wrong set would change `next`, `has_more` or a page count. A leak
# keyed to a threshold that this world never reaches (for example 1000 rows) is NOT detectable;
# the check is a guard against the likely mistakes, not a proof.
#
# A POSITIVE CONTROL (S2-13 review F2). A filtered list could hide the seeded row from the
# victim's own view, so a leak computed over the same filtered set would not change between the
# rounds and the check would pass vacuously. The victim's own admin therefore lists the endpoint
# before and after the extra row: the count must equal `visible_count` and rise by exactly one.
# These requests use page sizes T and T+1, so every row the victim owns fits on one page: a
# `count` that differs from the rows really listed fails too (S2-03 review H4). Otherwise a view
# that counts the seeded row but does not list it would satisfy the control.
#
# THE PAGE SIZE PARAMETER IS PROVED (S2-24 review finding 1). A view that ignores the declared
# `page_size_param` answers every boundary request with its default page, so the threshold is
# never reached. The victim's admin therefore also asks for one row fewer than they own and must
# get exactly that many.
#
# Nondeterminism is not masked. A control pair of identical requests, made BEFORE the victim
# row exists, must already be identical; otherwise the check fails with "nondeterministic". A
# check that cannot run is never skipped.

Fingerprint = tuple[Any, ...]
_STATUS, _REASON, _HEADERS, _COOKIES, _BODY = range(5)


def response_fingerprint(response: HttpResponse) -> Fingerprint:
    """Everything a caller can observe of a response. Exact: no normalisation."""
    headers = sorted((k.lower(), str(v)) for k, v in response.items())
    cookies: list[tuple[str, str, tuple[tuple[str, str], ...]]] = []
    for name, morsel in sorted(response.cookies.items()):
        attrs = tuple(sorted((k, str(v)) for k, v in morsel.items()))
        cookies.append((name, morsel.value, attrs))
    return (
        response.status_code,
        response.reason_phrase,
        headers,
        cookies,
        bytes(response.content),
    )


def _describe_difference(before: Fingerprint, after: Fingerprint) -> str:
    parts: list[str] = []
    for label, i in (("status", _STATUS), ("reason", _REASON)):
        if before[i] != after[i]:
            parts.append(f"{label} {before[i]!r} -> {after[i]!r}")
    for label, i in (("headers", _HEADERS), ("cookies", _COOKIES)):
        if before[i] != after[i]:
            gone = [h for h in before[i] if h not in after[i]]
            new = [h for h in after[i] if h not in before[i]]
            parts.append(f"{label} {gone} -> {new}")
    if before[_BODY] != after[_BODY]:
        parts.append(f"body {before[_BODY][:200]!r} -> {after[_BODY][:200]!r}")
    return "; ".join(parts)


def all_tenant_rows(endpoint: Endpoint) -> int:
    """Rows of the endpoint's model in EVERY tenant (test-only unscoped read)."""
    total: int = endpoint.model.objects.all_tenants().count()
    return total


def boundary_sizes(endpoint: Endpoint) -> list[int]:
    """Page sizes T and T+1 for the page-boundary variants; [] for an unpaginated list."""
    if endpoint.page_size_param is None or endpoint.max_page_size is None:
        return []
    total = all_tenant_rows(endpoint)
    if total + 1 > endpoint.max_page_size:
        raise AssertionError(
            f"{endpoint.url_name}: the test world already has {total} rows, so a page of "
            f"{total + 1} exceeds max_page_size={endpoint.max_page_size} and the page-boundary "
            "check cannot run. Seed fewer rows in the world; never skip the check."
        )
    return [max(total, 1), total + 1]


def differential_requests(
    endpoint: Endpoint, victim: Tenant, victim_obj: Any, list_url: str, sizes: list[int]
) -> list[tuple[str, str, dict[str, str]]]:
    """(method, url, headers) variants repeated before and after the victim row is added."""
    variants: list[tuple[str, str, dict[str, str]]] = [
        (method, list_url, {}) for method in ("GET", "HEAD", "OPTIONS")
    ]
    variants += [
        ("GET", list_url, {"HTTP_X_TENANT": str(victim.pk)}),
        ("GET", list_url, {"HTTP_X_TENANT": victim.slug}),
    ]
    variants += [
        ("GET", f"{list_url}?{urlencode(params)}", {})
        for params in list_attacks(endpoint, victim, victim_obj)
    ]
    if endpoint.page_size_param is not None:
        for size in sizes:
            for page in ("1", "2"):
                query = urlencode({endpoint.page_size_param: str(size), "page": page})
                variants.append(("GET", f"{list_url}?{query}", {}))
    return variants


def _list_body(response: HttpResponse, who: str) -> tuple[Any, list[Any]]:
    """The decoded body of a list response and the rows in it; fails if there are none to read."""
    assert response.status_code == 200, f"{who}: own list gave {response.status_code}"
    if response["Content-Type"].startswith("text/csv"):  # one row per line under the header
        text = bytes(response.content).decode("utf-8-sig")
        listed = list(csv.reader(io.StringIO(text)))[1:]
        return listed, listed
    data = json.loads(bytes(response.content))
    rows = data.get("results") if isinstance(data, dict) else data
    assert isinstance(rows, list), f"{who}: cannot read a row count from the list body"
    return data, rows


def visible_in_list(response: HttpResponse, who: str) -> int:
    """How many rows the caller's list really shows, for a response that holds all of them.

    A `count` in the body must agree with the rows listed (S2-03 review H4). The caller must ask
    for a page that fits every row, or a correct second page would look like a hidden row.
    """
    data, listed = _list_body(response, who)
    rows = len(listed)
    if isinstance(data, dict):
        assert data.get("count", rows) == rows, (
            f"{who}: the caller's own list says count={data['count']} but shows {rows} rows on a "
            "page that fits them all; a row that is counted but not listed would make the "
            "positive control vacuous"
        )
    return rows


def assert_page_size_param_is_read(
    endpoint: Endpoint, client: APIClient, list_url: str, owned: int, who: str
) -> None:
    """The view really reads the declared page_size_param (S2-24 review finding 1).

    `owned` is how many rows the caller's list shows in full. Asking for one fewer must give
    exactly one fewer; a view that ignores the parameter gives its default page instead. The
    request names page 1, like the boundary requests, so it proves the same query they send.
    """
    if endpoint.page_size_param is None:
        return
    assert owned >= 2, (
        f"{who}: the caller's own list shows {owned} rows, so a smaller page cannot prove that "
        f"the view reads {endpoint.page_size_param!r}. Seed at least two rows"
    )
    size = owned - 1
    query = urlencode({endpoint.page_size_param: str(size), "page": "1"})
    _, listed = _list_body(send(client, "GET", f"{list_url}?{query}"), who)
    assert len(listed) == size, (
        f"{who}: {endpoint.url_name} was asked for {endpoint.page_size_param}={size} and listed "
        f"{len(listed)} rows, so the view does not read the declared page_size_param and the "
        "page-boundary leak check would be vacuous. Fix the registration or the view"
    )


def _own_list_count(
    endpoint: Endpoint, client: APIClient, list_url: str, size: int, who: str
) -> int:
    url = list_url
    if endpoint.page_size_param is not None:
        url = f"{list_url}?{urlencode({endpoint.page_size_param: str(size)})}"
    return visible_in_list(send(client, "GET", url), who)


def looks_paginated(response: HttpResponse) -> bool:
    """True if a list response has the shape of a paginated one (S2-03 review H1)."""
    if response.status_code != 200:
        return False
    if response.has_header("Link"):
        return True
    try:
        data = json.loads(bytes(response.content))
    except ValueError:
        return False
    return isinstance(data, dict) and bool({"count", "next", "previous", "results"} & set(data))


def assert_pagination_declared(
    endpoint: Endpoint, client: APIClient, list_url: str, who: str
) -> None:
    """A list registered with an unpaginated_reason must not look paginated.

    Otherwise the page-boundary check (S2-13 F1) would silently not run. Registration already
    forces the choice (S2-03 review R-H1); this catches a declaration that is wrong or stale.
    """
    if endpoint.page_size_param is not None:
        return
    response = send(client, "GET", list_url)
    assert not looks_paginated(response), (
        f"{who}: {endpoint.url_name} is a paginated list registered without page_size_param "
        f"(unpaginated_reason: {endpoint.unpaginated_reason!r}), so the page-boundary leak check "
        "would be skipped. Declare page_size_param and max_page_size instead"
    )


def assert_list_independent_of_victim(
    endpoint: Endpoint,
    client: APIClient,
    victim: Tenant,
    victim_obj: Any,
    list_url: str,
    who: str,
    *,
    victim_client: APIClient | None = None,
    expect_ok: bool = False,
) -> None:
    """Adding a row to the victim tenant must not change ANY byte of the caller's responses.

    Catches numeric and structural leaks (header or body counts, pagination totals, and, for a
    paginated endpoint, threshold leaks at the page boundary) that carry no marker.
    `victim_client` (the victim's own admin) enables the positive control that the seeded row
    is visible in the victim's own list; `expect_ok` requires the boundary request to succeed
    (members: a 400 there would make the boundary check vacuous).
    """
    if expect_ok:  # a member: the list answers 200 and shows its shape
        assert_pagination_declared(endpoint, client, list_url, who)
    sizes = boundary_sizes(endpoint)
    variants = differential_requests(endpoint, victim, victim_obj, list_url, sizes)
    control_1 = [send(client, m, u, None, h) for m, u, h in variants]
    control_2 = [send(client, m, u, None, h) for m, u, h in variants]
    for (method, url, headers), first, second in zip(variants, control_1, control_2, strict=True):
        a, b = response_fingerprint(first), response_fingerprint(second)
        assert a == b, (
            f"{who}: {method} {url} {headers or ''} is nondeterministic even with no change "
            f"({_describe_difference(a, b)}); the differential check cannot judge it. Make the "
            "response deterministic; do not mask fields without a security review"
        )
    if expect_ok and sizes and endpoint.page_size_param is not None:
        size = sizes[0]
        query = urlencode({endpoint.page_size_param: str(size), "page": "1"})
        boundary = next(
            r for (m, u, _), r in zip(variants, control_1, strict=True) if u.endswith(query)
        )
        assert boundary.status_code == 200, (
            f"{who}: the page-boundary request (page_size={size}) gave {boundary.status_code}; "
            "the boundary check would be vacuous. Fix the endpoint or the registration"
        )
    size_before, size_after = (sizes[0], sizes[-1]) if sizes else (0, 0)
    if victim_client is not None:
        shown_before = _own_list_count(endpoint, victim_client, list_url, size_before, who)
        expected_before = own_count(endpoint, victim)
        assert shown_before == expected_before, (
            f"{who}: the victim's own list shows {shown_before} rows but the registration "
            f"expects {expected_before}; fix `visible_count` or the endpoint so the positive "
            "control means something"
        )
    # The only change between the two rounds: one more victim row, or another value in its only one.
    if endpoint.change_only_row is not None:
        assert own_count(endpoint, victim) == 1, f"{endpoint.url_name}: not one row per tenant"
        own_before = _body(send(victim_client, "GET", list_url)) if victim_client else None
        with tenant_context(victim):
            endpoint.change_only_row(endpoint.model.objects.get())
        if victim_client is not None:
            own_after = _body(send(victim_client, "GET", list_url))
            assert own_after != own_before, (
                f"{who}: the victim's own list does not show what `change_only_row` changed"
            )
    else:
        seed(endpoint, victim)
    if victim_client is not None and endpoint.change_only_row is None:
        shown_after = _own_list_count(endpoint, victim_client, list_url, size_after, who)
        assert shown_after == shown_before + 1 == own_count(endpoint, victim), (
            f"{who}: the seeded row is not visible in the victim's own list (it showed "
            f"{shown_before} rows, now {shown_after}); a filtered list would pass the "
            "differential vacuously. Set `seed` or `visible_count` so the new row is listed"
        )
        assert_page_size_param_is_read(endpoint, victim_client, list_url, shown_after, who)
    after = [send(client, m, u, None, h) for m, u, h in variants]
    for (method, url, headers), first, second in zip(variants, control_1, after, strict=True):
        a, b = response_fingerprint(first), response_fingerprint(second)
        assert a == b, (
            f"{who}: {method} {url} {headers or ''} differential leak: the response changed "
            f"when another tenant gained a row ({_describe_difference(a, b)})"
        )


def assert_list_counts_own(
    endpoint: Endpoint, client: APIClient, actor: Tenant, list_url: str, who: str
) -> None:
    """The row count in a JSON list response equals the caller's own rows, not all tenants'."""
    response = send(client, "GET", list_url)
    if response.status_code != 200:
        return  # a role that may not list is covered by the denial checks
    expected = own_count(endpoint, actor)
    if response["Content-Type"].startswith("text/csv"):
        _, listed = _list_body(response, who)
        assert len(listed) == expected, f"{who}: {len(listed)} lines, caller owns {expected}"
        return
    try:
        data = json.loads(_body(response))
    except ValueError:
        return
    if isinstance(data, list):
        assert len(data) == expected, f"{who}: list has {len(data)} rows, caller owns {expected}"
    elif isinstance(data, dict):
        for key in ("count", "total"):
            if key in data:
                assert data[key] == expected, f"{who}: {key}={data[key]}, caller owns {expected}"
        results = data.get("results")
        if isinstance(results, list):
            assert len(results) <= expected, (
                f"{who}: {len(results)} results, caller owns {expected}"
            )


def assert_can_create_own(
    endpoint: Endpoint, client: APIClient, sample: Any, actor: Tenant, list_url: str, who: str
) -> None:
    """Positive control: a valid payload really creates one row in the caller's own tenant."""
    before = len(snapshot(endpoint, actor))
    response = send(client, "POST", list_url, endpoint.own_body(sample))
    assert response.status_code == 201, (
        f"{who}: own-tenant create expected 201, got {response.status_code}; fix the "
        "Endpoint payload (or set writable=False with a reason) so the checks test something"
    )
    assert len(snapshot(endpoint, actor)) > before, f"{who}: create returned 201 but added no row"


def assert_cannot_create_in_other_tenant(
    endpoint: Endpoint,
    client: APIClient,
    victim_obj: Any,
    actor: Tenant,
    list_url: str,
    who: str,
) -> None:
    """POST naming the other tenant (and its related rows): nothing is created there.

    A 201 is acceptable only if the row landed in the actor's own tenant.
    """
    own = seed(endpoint, actor)
    payload = {**endpoint.payload(victim_obj), "tenant": victim_obj.tenant_id}
    payload["tenant_id"] = victim_obj.tenant_id
    # (1) An otherwise VALID body plus a tenant key: a strict serializer must refuse BECAUSE of
    # the tenant key; a lenient one must ignore it and create in the caller's tenant (S2-03 H2).
    valid = {**endpoint.own_body(own), "tenant": victim_obj.tenant_id}
    valid["tenant_id"] = victim_obj.tenant_id
    count = len(snapshot(endpoint, actor))
    injected = _attempt(
        endpoint,
        client,
        "POST",
        list_url,
        valid,
        victims=[victim_obj.tenant],
        allowed=frozenset({201, 400, 403, 404, 405}),
        who=f"{who} (tenant key, valid body)",
    )
    if injected.status_code == 400:
        assert "tenant" in _body(injected), (
            f"{who}: a valid body plus a tenant key was refused for another reason, so the "
            "tenant injection was never evaluated"
        )
    elif injected.status_code == 201:
        assert len(snapshot(endpoint, actor)) == count + 1, (
            f"{who}: create returned 201 but no row appeared in the caller's own tenant"
        )
    # (2) The victim's related rows, no tenant key, is covered by assert_foreign_fk_refused.
    before = len(snapshot(endpoint, actor))
    response = _attempt(
        endpoint,
        client,
        "POST",
        list_url,
        payload,
        victims=[victim_obj.tenant],
        allowed=CREATE_OK,
        who=who,
    )
    if response.status_code == 201:
        assert len(snapshot(endpoint, actor)) == before + 1, (
            f"{who}: create returned 201 but no row appeared in the caller's own tenant"
        )


def assert_foreign_fk_refused(
    endpoint: Endpoint, client: APIClient, victim_obj: Any, actor: Tenant, list_url: str, who: str
) -> None:
    """A body naming another tenant's related rows is a 400 that looks exactly like a body naming
    ids that exist nowhere: it creates nothing, audits nothing and reveals no existence."""
    if endpoint.foreign_fk_payload is None or endpoint.missing_fk_payload is None:
        assert endpoint.no_foreign_keys_reason.strip() or not tenant_foreign_keys(endpoint.model), (
            f"{who}: {endpoint.url_name} has foreign keys but no foreign key payloads"
        )
        return
    from audit.models import AuditEvent

    events_before = AuditEvent.objects.all_tenants().count()
    own_before = len(snapshot(endpoint, actor))
    foreign = _attempt(
        endpoint,
        client,
        "POST",
        list_url,
        endpoint.foreign_fk_payload(victim_obj),
        victims=[victim_obj.tenant],
        allowed=REFUSED_FOREIGN_FK,
        who=f"{who} (foreign fk)",
    )
    missing = send(client, "POST", list_url, endpoint.missing_fk_payload(victim_obj))
    assert _shape(foreign, []) == _shape(missing, []), (
        f"{who}: another tenant's related id answers differently from an id that exists nowhere "
        f"({foreign.status_code} vs {missing.status_code}); that reveals which ids exist"
    )
    assert len(snapshot(endpoint, actor)) == own_before, f"{who}: a refused create wrote a row"
    assert AuditEvent.objects.all_tenants().count() == events_before, (
        f"{who}: a refused create recorded an audit event"
    )


def assert_foreign_fk_refused_on_update(
    endpoint: Endpoint, client: APIClient, own_obj: Any, victim_obj: Any, who: str
) -> None:
    """PUT and PATCH of an OWN row naming another tenant's related rows: a 400 that looks exactly
    like one naming ids that exist nowhere; nothing changes in either tenant (S2-03 H2)."""
    if endpoint.foreign_fk_payload is None or endpoint.missing_fk_payload is None:
        return
    from audit.models import AuditEvent

    url = url_for(endpoint, own_obj)
    for method in ("PUT", "PATCH"):
        events_before = AuditEvent.objects.all_tenants().count()
        own_before = snapshot(endpoint, own_obj.tenant)
        foreign = _attempt(
            endpoint,
            client,
            method,
            url,
            endpoint.foreign_fk_payload(victim_obj),
            victims=[victim_obj.tenant],
            allowed=REFUSED_FOREIGN_FK,
            who=f"{who} (foreign fk on update)",
        )
        missing = send(client, method, url, endpoint.missing_fk_payload(victim_obj))
        assert _shape(foreign, []) == _shape(missing, []), (
            f"{who}: {method} naming another tenant's related id answers differently from an id "
            f"that exists nowhere ({foreign.status_code} vs {missing.status_code})"
        )
        assert snapshot(endpoint, own_obj.tenant) == own_before, f"{who}: {method} changed a row"
        assert AuditEvent.objects.all_tenants().count() == events_before, (
            f"{who}: a refused {method} recorded an audit event"
        )


def assert_role_cannot_write(
    endpoint: Endpoint, client: APIClient, method: str, own_obj: Any, who: str
) -> None:
    """A role outside `writer_roles` gets 403 for a valid write in its own tenant."""
    got = send(client, method, url_for(endpoint, own_obj), endpoint.own_body(own_obj)).status_code
    assert got == 403, f"{who}: not in writer_roles, so {method} must be 403, got {got}"


def assert_refused_outsider(
    endpoint: Endpoint,
    client: APIClient,
    urls: list[str],
    payload: dict[str, Any],
    victims: list[Tenant],
    allowed: frozenset[int],
    who: str,
) -> None:
    """Every method on every URL is refused for anonymous or tenant-less callers."""
    for url in urls:
        for method in ALL_METHODS:
            _attempt(
                endpoint,
                client,
                method,
                url,
                payload if method in BODY_METHODS else None,
                victims=victims,
                allowed=allowed,
                who=who,
            )


def assert_can_read_own(endpoint: Endpoint, client: APIClient, own_obj: Any, who: str) -> None:
    """Positive control: the route is really wired, and a member sees their own row."""
    response = send(client, "GET", url_for(endpoint, own_obj))
    assert response.status_code == 200, (
        f"{who}: own GET {endpoint.url_name} gave {response.status_code}"
    )
    assert endpoint.marker(own_obj) in _body(response), f"{who}: own row missing"


# ---- the full scenario -------------------------------------------------------------


def run_member_scenarios(endpoint: Endpoint, world: World, actor: Side, victim: Side) -> None:
    own, own2 = seed(endpoint, actor.tenant), seed(endpoint, actor.tenant)
    other, _other2 = seed(endpoint, victim.tenant), seed(endpoint, victim.tenant)
    admin = World.client_for(actor.users[Role.ADMIN.value])
    url = url_for(endpoint, own)
    admin_who = f"admin@{actor.tenant.slug}"
    # Positive controls first: they prove the route is wired and the payload is valid.
    if endpoint.readable:
        assert_can_read_own(endpoint, admin, own, admin_who)
    if endpoint.writable:
        if endpoint.kind == "list":
            assert_can_create_own(endpoint, admin, own, actor.tenant, url, admin_who)
        else:
            patch = send(admin, "PATCH", url_for(endpoint, own2), endpoint.own_body(own2))
            assert patch.status_code == 200, (
                f"{admin_who}: own PATCH expected 200, got {patch.status_code}; fix the "
                "Endpoint payload or set writable=False with a reason"
            )
            gone = send(admin, "DELETE", url_for(endpoint, own2))
            if endpoint.deletable:
                assert gone.status_code == 204, f"{admin_who}: own DELETE gave {gone.status_code}"
            else:
                assert gone.status_code == 405, (
                    f"{admin_who}: DELETE must be refused with 405 "
                    f"({endpoint.not_deletable_reason}), got {gone.status_code}"
                )
                assert snapshot(endpoint, actor.tenant), f"{admin_who}: DELETE removed rows"
    for role in Role:
        who = f"{role.value}@{actor.tenant.slug} vs {victim.tenant.slug}"
        client = World.client_for(actor.users[role.value])
        if endpoint.kind == "detail":
            assert_cannot_read(endpoint, client, other, who)
            assert_cannot_write(endpoint, client, other, who)
            assert_cannot_delete(endpoint, client, other, who)
            assert_no_existence_oracle(endpoint, client, other, who)
            if endpoint.writable:
                if role in endpoint.writer_roles:
                    assert_foreign_fk_refused_on_update(endpoint, client, own, other, who)
                else:
                    assert_role_cannot_write(endpoint, client, "PATCH", own, who)
        else:
            list_url = url_for(endpoint, other)
            may_read = role in endpoint.reader_roles
            if not may_read:
                got = send(client, "GET", list_url).status_code
                assert got == 403, f"{who}: not in reader_roles, so GET must be 403, got {got}"
            assert_list_excludes_other_tenant(endpoint, client, victim.tenant, list_url, who)
            assert_list_independent_of_victim(
                endpoint,
                client,
                victim.tenant,
                other,
                list_url,
                who,
                victim_client=World.client_for(victim.users[Role.ADMIN.value]),
                expect_ok=may_read,
            )
            if endpoint.readable:
                assert_list_counts_own(endpoint, client, actor.tenant, list_url, who)
            if endpoint.writable:
                assert_cannot_create_in_other_tenant(
                    endpoint, client, other, actor.tenant, list_url, who
                )
                if role in endpoint.writer_roles:
                    assert_foreign_fk_refused(endpoint, client, other, actor.tenant, list_url, who)
                else:
                    assert_role_cannot_write(endpoint, client, "POST", own, who)
            for method in ("PUT", "PATCH", "DELETE"):
                _attempt(
                    endpoint,
                    client,
                    method,
                    list_url,
                    endpoint.payload(other) if method in BODY_METHODS else None,
                    victims=[victim.tenant],
                    allowed=DENIED,
                    who=who,
                )


def run_outsider_scenarios(endpoint: Endpoint, world: World) -> None:
    """Anonymous, tenant-less, inactive and superuser-without-membership callers get nothing."""
    objs = [seed(endpoint, world.a.tenant), seed(endpoint, world.b.tenant)]
    urls = sorted({url_for(endpoint, o) for o in objs})
    victims = [world.a.tenant, world.b.tenant]
    payload = endpoint.payload(objs[1])
    if endpoint.kind == "list":
        for label, caller in (
            ("anonymous", APIClient()),
            ("no-membership", World.client_for(world.no_membership)),
            ("superuser", World.client_for(world.superuser)),
            ("inactive-membership", World.client_for(world.inactive_member)),
            ("deactivated-tenant", World.client_for(world.c.users[Role.ADMIN.value])),
        ):
            assert_list_independent_of_victim(
                endpoint, caller, world.b.tenant, objs[1], urls[0], label
            )
    assert_refused_outsider(
        endpoint, APIClient(), urls, payload, victims, UNAUTHENTICATED_DENIED, "anonymous"
    )
    for label, user in (
        ("no-membership", world.no_membership),
        ("superuser", world.superuser),
        ("inactive-membership", world.inactive_member),
        ("deactivated-tenant", world.c.users[Role.ADMIN.value]),
    ):
        assert_refused_outsider(
            endpoint, World.client_for(user), urls, payload, victims, NO_TENANT_DENIED, label
        )


def run_all_scenarios(endpoint: Endpoint, world: World) -> None:
    """Both directions (A attacks B, B attacks A) for every role, plus the outsiders."""
    run_member_scenarios(endpoint, world, world.a, world.b)
    run_member_scenarios(endpoint, world, world.b, world.a)
    run_outsider_scenarios(endpoint, world)
