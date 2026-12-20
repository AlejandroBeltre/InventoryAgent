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

import json
import re
from typing import Any
from urllib.parse import urlencode

from accounts.roles import Role
from django.http import HttpResponse
from django.urls import reverse
from rest_framework.response import Response
from rest_framework.test import APIClient
from tenants.context import tenant_context
from tenants.models import Tenant

from .registry import Endpoint
from .world import Side, World

ALL_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
BODY_METHODS = {"POST", "PUT", "PATCH"}
DENIED = frozenset({403, 404, 405})  # cross-tenant attempt by an authenticated member
UNAUTHENTICATED_DENIED = frozenset({401, 403})
NO_TENANT_DENIED = frozenset({403})
CREATE_OK = frozenset({201, 403, 404, 405})  # 201 only if the row landed in the actor's tenant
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
    with tenant_context(tenant):
        rows = list(endpoint.model.objects.all())
    return [endpoint.marker(row) for row in rows]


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
    except Exception as exc:
        raise AssertionError(
            f"{method} {url} raised {type(exc).__name__}: {exc} (must return a clean denial)"
        ) from exc
    return response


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
    for method in ("GET", "PUT", "PATCH", "DELETE"):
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
# requests, so their ids, timestamps and ordering are identical and need NO
# normalisation. Everything that differs must be explained by the two normalisations
# below; nothing else is masked.
#
# NORMALISATIONS (each judged: could it ever carry victim-dependent data?)
#   N1  The `Date` header is dropped. It is the server clock at response time, set by
#       the WSGI layer; no view or tenant row can influence it, so removing it cannot
#       hide a leak. (A `Date` set by a view would equally be a clock, not a count.)
#   N2  The VALUE of the framework cookies `csrftoken` and `sessionid` is replaced by
#       "<token>", and the `expires` attribute of any cookie is dropped (a clock value
#       like N1), but ONLY when the value has the shape of a framework-generated random
#       token (csrftoken: 32 or 64 chars of [A-Za-z0-9]; sessionid: 32 chars of
#       [a-z0-9]). A numeric or short value (a count), or any other cookie name, is
#       compared exactly, so a view cannot hide a count in these cookies unless it
#       encodes it as a 32+ character random-looking token.
#
# Deliberately NOT normalised: Content-Length (a HEAD response has no body, so it is
# the only place a size leak would show), ETag and Last-Modified (derived from data),
# Link, Vary, Allow, X-* headers, the body (byte for byte), status, header names.
#
# Nondeterminism that N1 and N2 do not explain is not masked. A control pair of
# identical requests, made BEFORE the victim row exists, must already be identical;
# otherwise the check fails with "nondeterministic" so the response is fixed or a
# human decides on a new normalisation. A check that cannot run is never skipped.

_CSRF_TOKEN = re.compile(r"^[A-Za-z0-9]{32}$|^[A-Za-z0-9]{64}$")
_SESSION_KEY = re.compile(r"^[a-z0-9]{32}$")
_TOKEN_COOKIES = {"csrftoken": _CSRF_TOKEN, "sessionid": _SESSION_KEY}

Fingerprint = tuple[Any, ...]


def response_fingerprint(response: HttpResponse) -> Fingerprint:
    """Everything a caller can observe of a response, minus normalisations N1 and N2."""
    headers = sorted((k.lower(), str(v)) for k, v in response.items() if k.lower() != "date")
    cookies: list[tuple[str, str, tuple[tuple[str, str], ...]]] = []
    for name, morsel in sorted(response.cookies.items()):
        value = morsel.value
        pattern = _TOKEN_COOKIES.get(name)
        if pattern is not None and pattern.match(value):
            value = "<token>"
        attrs = tuple(sorted((k, str(v)) for k, v in morsel.items() if v and k != "expires"))
        cookies.append((name, value, attrs))
    return (response.status_code, headers, cookies, bytes(response.content))


def _describe_difference(before: Fingerprint, after: Fingerprint) -> str:
    parts: list[str] = []
    if before[0] != after[0]:
        parts.append(f"status {before[0]} -> {after[0]}")
    for label, i in (("headers", 1), ("cookies", 2)):
        if before[i] != after[i]:
            gone = [h for h in before[i] if h not in after[i]]
            new = [h for h in after[i] if h not in before[i]]
            parts.append(f"{label} {gone} -> {new}")
    if before[3] != after[3]:
        parts.append(f"body {before[3][:200]!r} -> {after[3][:200]!r}")
    return "; ".join(parts)


def differential_requests(
    endpoint: Endpoint, victim: Tenant, victim_obj: Any, list_url: str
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
    return variants


def assert_list_independent_of_victim(
    endpoint: Endpoint,
    client: APIClient,
    victim: Tenant,
    victim_obj: Any,
    list_url: str,
    who: str,
) -> None:
    """Adding a row to the victim tenant must not change ANY byte of the caller's responses.

    Catches numeric and structural leaks (header or body counts, pagination totals)
    that carry no marker. See the block comment above for what is normalised and why.
    """
    variants = differential_requests(endpoint, victim, victim_obj, list_url)
    control_1 = [send(client, m, u, None, h) for m, u, h in variants]
    control_2 = [send(client, m, u, None, h) for m, u, h in variants]
    for (method, url, headers), first, second in zip(variants, control_1, control_2, strict=True):
        a, b = response_fingerprint(first), response_fingerprint(second)
        assert a == b, (
            f"{who}: {method} {url} {headers or ''} is nondeterministic even with no change "
            f"({_describe_difference(a, b)}); the differential check cannot judge it. Make the "
            "response deterministic; do not mask fields without a security review"
        )
    seed(endpoint, victim)  # the only change between the two rounds: one more victim row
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
    try:
        data = json.loads(_body(response))
    except ValueError:
        return
    expected = own_count(endpoint, actor)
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
    response = send(client, "POST", list_url, endpoint.payload(sample))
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
    payload = {**endpoint.payload(victim_obj), "tenant": victim_obj.tenant_id}
    payload["tenant_id"] = victim_obj.tenant_id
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
            assert_can_create_own(endpoint, admin, other, actor.tenant, url, admin_who)
        else:
            patch = send(admin, "PATCH", url_for(endpoint, own2), endpoint.payload(own2))
            assert patch.status_code == 200, (
                f"{admin_who}: own PATCH expected 200, got {patch.status_code}; fix the "
                "Endpoint payload or set writable=False with a reason"
            )
            gone = send(admin, "DELETE", url_for(endpoint, own2))
            assert gone.status_code == 204, f"{admin_who}: own DELETE gave {gone.status_code}"
    for role in Role:
        who = f"{role.value}@{actor.tenant.slug} vs {victim.tenant.slug}"
        client = World.client_for(actor.users[role.value])
        if endpoint.kind == "detail":
            assert_cannot_read(endpoint, client, other, who)
            assert_cannot_write(endpoint, client, other, who)
            assert_cannot_delete(endpoint, client, other, who)
            assert_no_existence_oracle(endpoint, client, other, who)
        else:
            list_url = url_for(endpoint, other)
            assert_list_excludes_other_tenant(endpoint, client, victim.tenant, list_url, who)
            assert_list_independent_of_victim(endpoint, client, victim.tenant, other, list_url, who)
            if endpoint.readable:
                assert_list_counts_own(endpoint, client, actor.tenant, list_url, who)
            if endpoint.writable:
                assert_cannot_create_in_other_tenant(
                    endpoint, client, other, actor.tenant, list_url, who
                )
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
