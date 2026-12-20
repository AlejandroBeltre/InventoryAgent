"""Registry used by the harness meta-tests (not the production registry)."""

from __future__ import annotations

import uuid

from tenants.models import Tenant

from tests.harness.registry import Allowlist, Endpoint, Registry

from .models import Widget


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
    )


def build_registry(*, include_leaky: bool = False) -> tuple[Registry, Allowlist]:
    registry = Registry()
    for kind in ("list", "detail"):
        registry.register(widget_endpoint("widget", kind))
        if include_leaky:
            registry.register(widget_endpoint("leaky-widget", kind))
    allowlist = Allowlist()
    allowlist.allow("public", "Test-only public route; touches no tenant data.")
    allowlist.allow("api-root", "DRF DefaultRouter index: lists route URLs only, no tenant data.")
    return registry, allowlist


def token_routes_allowlisted(allowlist: Allowlist) -> Allowlist:
    for name in ("token-guarded", "token-bare"):
        allowlist.allow(name, "Covered by the dedicated non-session auth test (F5).")
    return allowlist
