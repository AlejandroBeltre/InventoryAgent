"""Registry used by the harness meta-tests (not the production registry)."""

from __future__ import annotations

import uuid
from typing import Any

from rest_framework.routers import APIRootView
from tenants.context import tenant_context
from tenants.models import Tenant

from tests.harness.registry import Allowlist, Endpoint, Registry

from . import api
from .models import Part, Widget

UNPAGINATED = "Test-only view with no pagination class: it returns every row the caller owns."


def seed_widget(tenant: Tenant) -> Widget:
    widget: Widget = Widget.objects.create(name=f"secret-{tenant.slug}-{uuid.uuid4().hex[:8]}")
    return widget


def widget_endpoint(prefix: str, kind: str) -> Endpoint:
    return Endpoint(
        url_name=f"{prefix}-{kind}",
        kind="list" if kind == "list" else "detail",
        model=Widget,
        seed=seed_widget,
        marker=lambda o: str(o.name),
        payload=lambda victim: {"name": f"hijack-{uuid.uuid4().hex}"},
        unpaginated_reason=UNPAGINATED if kind == "list" else "",
    )


def build_registry(*, include_leaky: bool = False) -> tuple[Registry, Allowlist]:
    registry = Registry()
    for kind in ("list", "detail"):
        registry.register(widget_endpoint("widget", kind))
        if include_leaky:
            registry.register(widget_endpoint("leaky-widget", kind))
            registry.register(widget_endpoint("update-leak-widget", kind))
    allowlist = Allowlist()
    allowlist.allow("public", "Test-only public route; touches no tenant data.", view=api.public)
    allowlist.allow(
        "api-root",
        "DRF DefaultRouter index: lists route URLs only, no tenant data.",
        view=APIRootView,
    )
    return registry, allowlist


def token_routes_allowlisted(allowlist: Allowlist) -> Allowlist:
    views = {
        "token-guarded": api.TokenWidgetsGuarded,
        "token-bare": api.TokenWidgetsBare,
        "token-bare-explicit": api.TokenWidgetsBareExplicit,
        "token-forgot": api.TokenWidgetsForgotPermission,
        "tenant-probe": api.TenantProbe,
    }
    for name, view in views.items():
        allowlist.allow(
            name, "Covered by the dedicated non-session auth tests (F5, S2-01).", view=view
        )
    return allowlist


# ---- S2-03: paginated widgets and parts (a foreign key to a widget) ----------------------------


def paged_widget_endpoint(prefix: str, kind: str, **overrides: Any) -> Endpoint:
    options: dict[str, Any] = {
        "url_name": f"{prefix}-{kind}",
        "kind": "list" if kind == "list" else "detail",
        "model": Widget,
        "seed": seed_widget,
        "marker": lambda o: str(o.name),
        "payload": lambda victim: {"name": f"new-{uuid.uuid4().hex}"},
        "page_size_param": "page_size" if kind == "list" else None,
        "max_page_size": 100 if kind == "list" else None,
    }
    options.update(overrides)
    return Endpoint(**options)


def seed_part(tenant: Tenant) -> Part:
    widget = seed_widget(tenant)
    part: Part = Part.objects.create(
        widget=widget, label=f"label-{tenant.slug}-{uuid.uuid4().hex[:8]}"
    )
    return part


def part_endpoint(prefix: str, kind: str) -> Endpoint:
    def body(widget_id: int) -> dict[str, Any]:
        return {"widget": widget_id, "label": f"new-{uuid.uuid4().hex[:10]}"}

    def own(obj: Part) -> dict[str, Any]:
        if kind == "detail":
            return body(obj.widget_id)
        with tenant_context(obj.tenant):
            return body(seed_widget(obj.tenant).pk)

    is_list = kind == "list"
    return Endpoint(
        url_name=f"{prefix}-{kind}",
        kind="list" if is_list else "detail",
        model=Part,
        seed=seed_part,
        marker=lambda o: str(o.label),
        payload=lambda victim: body(victim.widget_id),
        own_payload=own,
        foreign_fk_payload=lambda victim: body(victim.widget_id),
        missing_fk_payload=lambda victim: body(10**9),
        also_snapshot=(Widget,),
        page_size_param="page_size" if is_list else None,
        max_page_size=100 if is_list else None,
    )
