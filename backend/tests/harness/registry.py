"""The endpoint registry and the coverage check.

Every routed URL must be either an `Endpoint` in a `Registry` (and then run through
the cross-tenant scenarios) or an `Allowlist` entry with a written reason. There
is no third option, so a new endpoint without coverage fails the enumeration test.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from tenants.models import Tenant, TenantOwnedModel

from .routes import Route

Kind = Literal["list", "detail"]


def _default_payload(_: Any) -> dict[str, Any]:
    return {}


@dataclass(frozen=True)
class Endpoint:
    """Declares one named route for the cross-tenant scenarios.

    url_name   fully namespaced reverse() name. List and detail routes are separate.
    kind       "list" (collection URL) or "detail" (one object).
    model      the tenant-owned model behind the route (used to snapshot state).
    seed       creates ONE row owned by the tenant it is given; the harness already
               runs it inside tenant_context(tenant). The row must carry a value
               unique to that tenant (see `marker`).
    marker     a string that appears in any response body that leaks that row.
    url_kwargs reverse() kwargs for a seeded row. Default: {} for list, {"pk": obj.pk}
               for detail. Override for nested routes.
    payload    JSON body for write attempts, given the VICTIM tenant's row (so it can
               reference that tenant's foreign keys). Must be valid for the serializer and must
               generate FRESH values on every call: a created row can later become a
               victim row, and a reused value would be mistaken for a leak.
    readable   True if an own-tenant admin GET is expected to return 200 with the
               row's marker (the positive control that proves the URL is wired).
    """

    url_name: str
    kind: Kind
    model: type[TenantOwnedModel]
    seed: Callable[[Tenant], Any]
    marker: Callable[[Any], str]
    url_kwargs: Callable[[Any], dict[str, Any]] | None = None
    payload: Callable[[Any], dict[str, Any]] = _default_payload
    readable: bool = True

    def kwargs_for(self, obj: Any) -> dict[str, Any]:
        if self.url_kwargs is not None:
            return self.url_kwargs(obj)
        return {} if self.kind == "list" else {"pk": obj.pk}


@dataclass
class Registry:
    _endpoints: dict[str, Endpoint] = field(default_factory=dict)

    def register(self, endpoint: Endpoint) -> Endpoint:
        if endpoint.url_name in self._endpoints:
            raise ValueError(f"{endpoint.url_name} is already registered")
        self._endpoints[endpoint.url_name] = endpoint
        return endpoint

    @property
    def endpoints(self) -> list[Endpoint]:
        return list(self._endpoints.values())

    @property
    def names(self) -> set[str]:
        return set(self._endpoints)


@dataclass
class Allowlist:
    """Public or non-tenant routes. Key is a route string or a url name; a reason is mandatory."""

    _entries: dict[str, str] = field(default_factory=dict)

    def allow(self, key: str, reason: str) -> None:
        if not reason.strip():
            raise ValueError(f"Allowlist entry {key!r} needs a written reason")
        if key in self._entries:
            raise ValueError(f"{key!r} is already allowlisted")
        self._entries[key] = reason

    def matches(self, route: Route) -> bool:
        return route.route in self._entries or (
            route.name is not None and route.name in self._entries
        )

    @property
    def keys(self) -> set[str]:
        return set(self._entries)


def find_coverage_problems(
    routes: list[Route], registry: Registry, allowlist: Allowlist
) -> list[str]:
    """Human-readable problems; an empty list means every route is covered."""
    problems: list[str] = []
    route_keys: set[str] = set()
    for route in routes:
        route_keys.add(route.route)
        if route.name:
            route_keys.add(route.name)
        allowed = allowlist.matches(route)
        registered = route.name is not None and route.name in registry.names
        if allowed and registered:
            problems.append(f"{route.route!r} is both registered and allowlisted")
        elif not allowed and not registered:
            problems.append(
                f"route {route.route!r} (name={route.name!r}) has no cross-tenant coverage: "
                "register an Endpoint in tests/harness/endpoints.py, or allowlist it with a "
                "reason. Unnamed routes must be named so they can be registered."
            )
    for name in sorted(registry.names - route_keys):
        problems.append(f"registered endpoint {name!r} matches no routed URL (stale entry)")
    for key in sorted(allowlist.keys - route_keys):
        problems.append(f"allowlist entry {key!r} matches no routed URL (stale entry)")
    return problems
