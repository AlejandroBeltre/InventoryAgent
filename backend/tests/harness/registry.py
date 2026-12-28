"""The endpoint registry and the coverage check.

Every routed URL must be either an `Endpoint` in a `Registry` (and then run through
the cross-tenant scenarios) or an `Allowlist` entry with a written reason. There
is no third option, so a new endpoint without coverage fails the enumeration test.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from accounts.roles import Role
from tenants.models import Tenant, TenantOwnedModel

from .routes import Route

Kind = Literal["list", "detail"]


def _default_payload(_: Any) -> dict[str, Any]:
    return {}


def tenant_foreign_keys(model: type[TenantOwnedModel]) -> list[str]:
    """Names of the forward foreign keys of `model` that point at tenant-owned models."""
    names: list[str] = []
    for fld in model._meta.concrete_fields:
        related = fld.related_model
        if (
            fld.name != "tenant"
            and (fld.many_to_one or fld.one_to_one)
            and isinstance(related, type)
            and issubclass(related, TenantOwnedModel)
        ):
            names.append(fld.name)
    return names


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
    writable   True (default) if the route accepts writes: the harness then requires an
               own-tenant admin create (201) / update (200) / delete (204) to succeed, so a
               bad payload cannot turn the cross-tenant write checks into no-ops. Set
               False, with `read_only_reason`, for read-only routes.
    extra_query_params  more query-string attacks for list GETs (search, ordering,
               filters, pagination, a `tenant=` selector are always tried already).
    missing_kwargs      reverse() kwargs for a nonexistent id; override for non-integer
               or nested keys. The response for the victim's id must equal this one.
    visible_count       rows an own-tenant caller should see in the list (default: all
               rows of the model owned by that tenant).
    also_snapshot       related models whose victim rows are also compared before/after.
    own_payload  JSON body that is valid for creating or updating in the CALLER'S OWN tenant,
               given an own-tenant row (default: `payload`). Needed when the body names foreign
               keys: `payload(victim_row)` then names the victim's rows on purpose, which a
               correct endpoint refuses, so it cannot also be the positive control.
    foreign_fk_payload / missing_fk_payload  (both or neither) for list routes whose body names
               foreign keys, given a VICTIM row: a body that names the victim's related rows,
               and the same body naming ids that exist nowhere. The harness requires both to be
               refused with the SAME 400 (no existence oracle), creating nothing, auditing nothing.
    no_foreign_keys_reason  a written reason, REQUIRED when the model has a foreign key to a
               tenant-owned model but the two payload hooks above are not given (S2-03 review H2:
               the foreign-key checks are not opt-in). Registration fails otherwise.
    deletable  True (default) if DELETE on a detail route succeeds (204) for the own-tenant
               admin. False (with `not_deletable_reason`) if the resource has no delete: the
               harness then requires 405.
    page_size_param  query parameter that sets the page size, for paginated list routes (None
               for an unpaginated list). With `max_page_size` (the largest size the route
               accepts) it lets the differential check put the victim's extra row exactly across
               a page boundary (S2-13 review F1). The harness proves that the view really reads
               this parameter (S2-32), so a wrong name fails instead of skipping the check.
    unpaginated_reason  a written reason why a list route returns every row in one response.
               A list route MUST give either page_size_param or this (never both): registration
               fails otherwise, so the choice is explicit and reviewed (S2-03 review R-H1). The
               harness recognises DRF-style pagination by its shape, but not a bare array cut at
               N rows or a custom "has more" header, so state here what makes the list complete.
    readable   True if an own-tenant admin GET is expected to return 200 with the
               row's marker (the positive control that proves the URL is wired).
    reader_roles  the roles that may GET a list route (default: every role). For a route only
               some roles may read, the harness requires 403 for each of the others, so the
               declaration is itself tested and cannot hide a skipped check. Must include admin
               (the positive controls use it).
    writer_roles  the roles that may write on a writable route (default: admin and buyer). The
               harness runs the foreign-key checks for them and requires 403 for every other role.
    change_only_row  for a list route of a model with exactly one row per tenant, made with the
               tenant, so that `seed` cannot add another. Changes a value of the given row that the
               list shows. The differential check then uses this change instead of a new row, and
               requires that the victim's own list shows it.
    """

    url_name: str
    kind: Kind
    model: type[TenantOwnedModel]
    seed: Callable[[Tenant], Any]
    marker: Callable[[Any], str]
    url_kwargs: Callable[[Any], dict[str, Any]] | None = None
    payload: Callable[[Any], dict[str, Any]] = _default_payload
    readable: bool = True
    writable: bool = True
    read_only_reason: str = ""
    extra_query_params: tuple[dict[str, str], ...] = ()
    missing_kwargs: Callable[[Any], dict[str, Any]] | None = None
    visible_count: Callable[[Tenant], int] | None = None
    also_snapshot: tuple[type[TenantOwnedModel], ...] = ()
    own_payload: Callable[[Any], dict[str, Any]] | None = None
    change_only_row: Callable[[Any], None] | None = None
    foreign_fk_payload: Callable[[Any], dict[str, Any]] | None = None
    missing_fk_payload: Callable[[Any], dict[str, Any]] | None = None
    deletable: bool = True
    not_deletable_reason: str = ""
    page_size_param: str | None = None
    max_page_size: int | None = None
    unpaginated_reason: str = ""
    no_foreign_keys_reason: str = ""
    reader_roles: frozenset[Role] = frozenset(Role)
    writer_roles: frozenset[Role] = frozenset({Role.ADMIN, Role.BUYER})

    def __post_init__(self) -> None:
        if not self.writable and not self.read_only_reason.strip():
            raise ValueError(f"{self.url_name}: writable=False needs a written read_only_reason")
        if not self.deletable and not self.not_deletable_reason.strip():
            raise ValueError(
                f"{self.url_name}: deletable=False needs a written not_deletable_reason"
            )
        fks = tenant_foreign_keys(self.model)
        if fks and self.foreign_fk_payload is None and not self.no_foreign_keys_reason.strip():
            raise ValueError(
                f"{self.url_name}: {self.model.__name__} has foreign keys to tenant-owned models "
                f"{fks}: give foreign_fk_payload and missing_fk_payload so that another tenant's "
                "related ids are tested, or a written no_foreign_keys_reason"
            )
        if (self.foreign_fk_payload is None) != (self.missing_fk_payload is None):
            raise ValueError(
                f"{self.url_name}: foreign_fk_payload and missing_fk_payload go together"
            )
        if (self.page_size_param is None) != (self.max_page_size is None):
            raise ValueError(f"{self.url_name}: page_size_param and max_page_size go together")
        if self.page_size_param is not None and not self.page_size_param.strip():
            raise ValueError(f"{self.url_name}: page_size_param must not be blank")
        paginated = self.page_size_param is not None
        unpaginated = bool(self.unpaginated_reason.strip())
        if self.kind == "detail" and (paginated or unpaginated):
            raise ValueError(
                f"{self.url_name}: page_size_param and unpaginated_reason are for list routes only"
            )
        if self.kind == "list" and paginated == unpaginated:
            raise ValueError(
                f"{self.url_name}: a list route must declare exactly one of page_size_param (with "
                "max_page_size), so that the page-boundary leak check runs, or a written "
                "unpaginated_reason"
            )

        if Role.ADMIN not in self.reader_roles:
            raise ValueError(f"{self.url_name}: reader_roles must include admin")
        if Role.ADMIN not in self.writer_roles:
            raise ValueError(f"{self.url_name}: writer_roles must include admin")
        if self.kind == "detail" and self.reader_roles != frozenset(Role):
            raise ValueError(f"{self.url_name}: reader_roles is for list routes only")

    def own_body(self, own_obj: Any) -> dict[str, Any]:
        """The positive-control body: valid in the caller's own tenant."""
        return (self.own_payload or self.payload)(own_obj)

    def kwargs_for(self, obj: Any) -> dict[str, Any]:
        if self.url_kwargs is not None:
            return self.url_kwargs(obj)
        return {} if self.kind == "list" else {"pk": obj.pk}

    def missing_kwargs_for(self, obj: Any) -> dict[str, Any]:
        """reverse() kwargs for an id that exists nowhere (the existence-oracle control)."""
        if self.missing_kwargs is not None:
            return self.missing_kwargs(obj)
        return {k: (10**9 if isinstance(v, int) else v) for k, v in self.kwargs_for(obj).items()}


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


def view_target(callback: Any) -> str:
    """Stable name of the code behind a URL callback (class for DRF/CBV, else function)."""
    target = getattr(callback, "cls", None) or getattr(callback, "view_class", None)
    if target is None:
        target = getattr(callback, "__wrapped__", callback)
    return f"{getattr(target, '__module__', '?')}.{getattr(target, '__qualname__', repr(target))}"


def view_identity(callback: Any) -> tuple[str, tuple[tuple[str, str], ...]]:
    """target plus the viewset action map, so list and detail of one viewset differ."""
    actions = getattr(callback, "actions", None) or {}
    return view_target(callback), tuple(sorted(actions.items()))


@dataclass
class Allowlist:
    """Public or non-tenant routes.

    Key is a route string or a url name. A written reason and the exact view are
    mandatory: the entry only matches a pattern whose callback is that view, so a
    different view registered under an allowlisted name is reported, not waved through.
    """

    _entries: dict[str, tuple[str, str]] = field(default_factory=dict)  # key -> (reason, target)

    def allow(self, key: str, reason: str, *, view: Any) -> None:
        if not reason.strip():
            raise ValueError(f"Allowlist entry {key!r} needs a written reason")
        if key in self._entries:
            raise ValueError(f"{key!r} is already allowlisted")
        self._entries[key] = (reason, view_target(view))

    def key_for(self, route: Route) -> str | None:
        if route.route in self._entries:
            return route.route
        if route.name is not None and route.name in self._entries:
            return route.name
        return None

    def pinned_target(self, key: str) -> str:
        return self._entries[key][1]

    @property
    def keys(self) -> set[str]:
        return set(self._entries)


def find_coverage_problems(
    routes: list[Route], registry: Registry, allowlist: Allowlist
) -> list[str]:
    """Human-readable problems; an empty list means every route is covered."""
    problems: list[str] = []
    route_keys: set[str] = set()
    identities: dict[str, set[tuple[str, tuple[tuple[str, str], ...]]]] = {}
    for route in routes:
        route_keys.add(route.route)
        if route.name:
            route_keys.add(route.name)
            identities.setdefault(route.name, set()).add(view_identity(route.callback))
    # One name must mean one view. Format-suffix variants share the view, so they pass;
    # a second, different view reusing a covered name would otherwise hide behind it.
    for name, ids in sorted(identities.items()):
        if len(ids) > 1:
            targets = sorted(t for t, _ in ids)
            problems.append(
                f"url name {name!r} is shared by different views {targets}; "
                "every pattern with one name must resolve to the same view"
            )
    for route in routes:
        key = allowlist.key_for(route)
        allowed = False
        if key is not None:
            pinned = allowlist.pinned_target(key)
            actual = view_target(route.callback)
            if pinned != actual:
                problems.append(
                    f"route {route.route!r} matches allowlist entry {key!r} but its view is "
                    f"{actual}, not the pinned {pinned}"
                )
                continue
            allowed = True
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
