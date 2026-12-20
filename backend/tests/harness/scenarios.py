"""Cross-tenant scenarios and the assert_* helpers they are built from.

Every helper raises AssertionError on a failure, including when the view itself
raises (a leaking or crashing endpoint must never pass). Each attempt also
snapshots the victim tenant's rows before and after, so any write that slipped
through is caught even if the response claimed to deny it.
"""

from __future__ import annotations

import json
from typing import Any

from accounts.roles import Role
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
CREATE_OK = frozenset({201, 400, 403, 404, 405})  # a create may succeed only in the actor's tenant


def snapshot(endpoint: Endpoint, tenant: Tenant) -> list[dict[str, Any]]:
    """All rows of the endpoint's model owned by `tenant` (test-only unscoped read)."""
    return list(
        endpoint.model.objects.all_tenants().filter(tenant_id=tenant.pk).order_by("pk").values()
    )


def markers_of(endpoint: Endpoint, tenant: Tenant) -> list[str]:
    with tenant_context(tenant):
        rows = list(endpoint.model.objects.all())
    return [endpoint.marker(row) for row in rows]


def seed(endpoint: Endpoint, tenant: Tenant) -> Any:
    with tenant_context(tenant):
        return endpoint.seed(tenant)


def url_for(endpoint: Endpoint, obj: Any) -> str:
    return reverse(endpoint.url_name, kwargs=endpoint.kwargs_for(obj))


def send(
    client: APIClient, method: str, url: str, payload: dict[str, Any] | None = None
) -> Response:
    """Issue a request; a view that raises is reported as an assertion failure."""
    try:
        if method in BODY_METHODS:
            body = json.dumps(payload or {})
            response: Response = client.generic(method, url, body, content_type="application/json")
        else:
            response = client.generic(method, url)
    except Exception as exc:
        raise AssertionError(
            f"{method} {url} raised {type(exc).__name__}: {exc} (must return a clean denial)"
        ) from exc
    return response


def _body(response: Response) -> str:
    text: str = bytes(response.content).decode("utf-8", errors="replace")
    return text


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
) -> Response:
    """One request that must be refused: status allowed, no victim marker, victim rows unchanged."""
    markers = [m for v in victims for m in markers_of(endpoint, v)]
    before = [snapshot(endpoint, v) for v in victims]
    response = send(client, method, url, payload)
    after = [snapshot(endpoint, v) for v in victims]
    label = f"{who}: {method} {url} -> {response.status_code}"
    assert before == after, f"{label} changed another tenant's data"
    assert response.status_code in allowed, f"{label} not in {sorted(allowed)}"
    body = _body(response)
    leaked = [m for m in markers if m and m in body]
    assert not leaked, f"{label} leaked another tenant's data {leaked}"
    return response


# ---- the reusable helpers --------------------------------------------------------


def assert_cannot_read(endpoint: Endpoint, client: APIClient, victim_obj: Any, who: str) -> None:
    """GET the other tenant's object by its real id: denied, and nothing of it in the body."""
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


def assert_list_excludes_other_tenant(
    endpoint: Endpoint, client: APIClient, victim: Tenant, list_url: str, who: str
) -> None:
    """A list endpoint never contains any row of the other tenant (200, or a denial)."""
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


def assert_cannot_create_in_other_tenant(
    endpoint: Endpoint, client: APIClient, victim_obj: Any, list_url: str, who: str
) -> None:
    """POST naming the other tenant (and its related rows): nothing is created there."""
    payload = {**endpoint.payload(victim_obj), "tenant": victim_obj.tenant_id}
    payload["tenant_id"] = victim_obj.tenant_id
    _attempt(
        endpoint,
        client,
        "POST",
        list_url,
        payload,
        victims=[victim_obj.tenant],
        allowed=CREATE_OK,
        who=who,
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


def _list_url(endpoint: Endpoint, obj: Any) -> str:
    return url_for(endpoint, obj)


def run_member_scenarios(endpoint: Endpoint, world: World, actor: Side, victim: Side) -> None:
    own = seed(endpoint, actor.tenant)
    other = seed(endpoint, victim.tenant)
    for role in Role:
        who = f"{role.value}@{actor.tenant.slug} vs {victim.tenant.slug}"
        client = World.client_for(actor.users[role.value])
        if endpoint.kind == "detail":
            assert_cannot_read(endpoint, client, other, who)
            assert_cannot_write(endpoint, client, other, who)
            assert_cannot_delete(endpoint, client, other, who)
        else:
            url = _list_url(endpoint, other)
            assert_list_excludes_other_tenant(endpoint, client, victim.tenant, url, who)
            assert_cannot_create_in_other_tenant(endpoint, client, other, url, who)
            for method in ("PUT", "PATCH", "DELETE"):
                _attempt(
                    endpoint,
                    client,
                    method,
                    url,
                    endpoint.payload(other) if method in BODY_METHODS else None,
                    victims=[victim.tenant],
                    allowed=DENIED,
                    who=who,
                )
    if endpoint.readable:
        admin = World.client_for(actor.users[Role.ADMIN.value])
        if endpoint.kind == "detail":
            assert_can_read_own(endpoint, admin, own, f"admin@{actor.tenant.slug}")
        else:
            response = send(admin, "GET", url_for(endpoint, own))
            assert response.status_code == 200, f"own list gave {response.status_code}"
            assert endpoint.marker(own) in _body(response), "own list lacks the own row"


def run_outsider_scenarios(endpoint: Endpoint, world: World) -> None:
    """Anonymous, tenant-less users and superusers without membership get nothing."""
    objs = [seed(endpoint, world.a.tenant), seed(endpoint, world.b.tenant)]
    urls = sorted({url_for(endpoint, o) for o in objs})
    victims = [world.a.tenant, world.b.tenant]
    payload = endpoint.payload(objs[1])
    assert_refused_outsider(
        endpoint, APIClient(), urls, payload, victims, UNAUTHENTICATED_DENIED, "anonymous"
    )
    for label, user in (("no-membership", world.no_membership), ("superuser", world.superuser)):
        assert_refused_outsider(
            endpoint, World.client_for(user), urls, payload, victims, NO_TENANT_DENIED, label
        )


def run_all_scenarios(endpoint: Endpoint, world: World) -> None:
    """Both directions (A attacks B, B attacks A) for every role, plus the outsiders."""
    run_member_scenarios(endpoint, world, world.a, world.b)
    run_member_scenarios(endpoint, world, world.b, world.a)
    run_outsider_scenarios(endpoint, world)
