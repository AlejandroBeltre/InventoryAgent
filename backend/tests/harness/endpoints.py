"""The production registry and allowlist. Later tasks add their endpoints here.

Every seed and payload generates a FRESH unique value on each call (a created row can later be a
victim row, and a reused value would be mistaken for a leak).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from accounts import mfa, mfa_views
from accounts import views as auth_views
from accounts.models import Membership, MfaEnrolmentLink, User
from accounts.roles import Role
from alerts.models import Alert, Code
from audit.models import AuditEvent
from audit.services import record_event
from catalog import views as catalog_views
from catalog.models import Category, Item, Location, Supplier, SupplierPart
from django.db import transaction
from django.utils import timezone
from forecasts.models import Forecast, ForecastRun
from history.models import Purchase, Sale, StockAdjustment, StockoutPeriod, StockRecord
from imports import views as import_views
from imports.models import ImportFile, ImportJob, ImportRowError
from policies.models import PolicySettings, RiskSettings
from proposals.approvals import approve
from proposals.contents import content_hash
from proposals.models import (
    Approval,
    Cancellation,
    ItemPlan,
    OrderDocument,
    Placement,
    Proposal,
    ProposalEdit,
    ProposalLine,
    ProposalRun,
    Rejection,
    RiskCheck,
    State,
)
from proposals.serializers import PlanInputsSerializer, PlanNumbersSerializer
from proposals.states import change_state
from tenants.context import tenant_context
from tenants.models import Tenant

from core.health import health
from core.schema_view import ApiDocsView, ApiSchemaView
from tests.membership_helpers import member
from tests.mfa_helpers import enable_mfa

from .registry import Allowlist, Endpoint, Kind, Registry
from .world import PASSWORD

REGISTRY = Registry()
ALLOWLIST = Allowlist()

ALLOWLIST.allow(
    "health",
    "Liveness/readiness probe for the platform. Returns only dependency up/down, "
    "touches no tenant data, and must work without authentication.",
    view=health,
)
ALLOWLIST.allow(
    "api-schema",
    "S2-25 OpenAPI schema: a static description of the API generated from code, identical for "
    "every tenant; reads and writes no tenant-owned model. Off unless API_SCHEMA_ENABLED, and "
    "then only for an authenticated member of a tenant; covered by tests/test_openapi_schema.py.",
    view=ApiSchemaView,
)
ALLOWLIST.allow(
    "api-docs",
    "Swagger UI page: a static HTML shell with nothing about the caller; reads and writes no "
    "tenant-owned model and does not contain the schema, which it loads from api-schema with the "
    "caller's own access token. Public by design, off unless API_SCHEMA_ENABLED; covered by "
    "tests/test_openapi_schema.py.",
    view=ApiDocsView,
)

# S2-01: the authentication endpoints. None of them reads or writes a tenant-owned model, so
# the generic scenarios (which seed and compare rows of a tenant-owned model) do not apply.
# They are covered instead by tests/test_auth_api.py, which includes the cross-tenant checks
# that make sense here: /me shows the caller's own tenant only and honours no selector,
# tokens never choose a tenant, and a tenantless caller reaches exactly three views.
_NO_TENANT_DATA = "Touches no tenant-owned model; covered by tests/test_auth_api.py. "
ALLOWLIST.allow(
    "accounts:login",
    _NO_TENANT_DATA + "Public by design: email and password in, tokens out; rate limited.",
    view=auth_views.LoginView,
)
ALLOWLIST.allow(
    "accounts:token-refresh",
    _NO_TENANT_DATA + "Public by design: authenticated by the refresh cookie, not a header.",
    view=auth_views.TokenRefreshView,
)
ALLOWLIST.allow(
    "accounts:logout",
    _NO_TENANT_DATA + "Revokes the caller's own token family; tenant-optional by design.",
    view=auth_views.LogoutView,
)
ALLOWLIST.allow(
    "accounts:me",
    _NO_TENANT_DATA
    + "Returns only the caller's own user, tenant and role, resolved from the database; "
    "tenant-optional by design. No tenant selector is honoured.",
    view=auth_views.MeView,
)
ALLOWLIST.allow(
    "accounts:password-change",
    _NO_TENANT_DATA + "Changes the caller's own password; tenant-optional by design.",
    view=auth_views.PasswordChangeView,
)
ALLOWLIST.allow(
    "accounts:password-reset",
    _NO_TENANT_DATA + "Public by design; same answer for every email.",
    view=auth_views.PasswordResetRequestView,
)
ALLOWLIST.allow(
    "accounts:password-reset-confirm",
    _NO_TENANT_DATA + "Public by design; authorised by a single-use emailed token.",
    view=auth_views.PasswordResetConfirmView,
)


# ---- S2-03: catalog (items, suppliers, supplier parts, locations) ------------------------------
#
# All four lists are paginated (page size 25 by default, 100 at most), so each registers
# page_size_param/max_page_size for the page-boundary differential (S2-13 review F1).

_NO_DELETE = (
    "Items, suppliers and supplier parts are never deleted (owner policy 2026-12-21: soft "
    "deletes only); they are deactivated with PATCH is_active=false (FR-B1), so DELETE is not "
    "routed (405)."
)


def _fresh() -> str:
    """A random token. Names built from it must not be able to contain another tenant's leak
    marker: the world's rows are called "supplier-a", "item-a", and a hex token that starts with
    "a" after "supplier-" would be a false positive (a 1 in 16 flake). So fresh payload names use
    spaces, never "item-" or "supplier-" followed by the token."""
    return uuid.uuid4().hex[:10]


def _seed_item(tenant: Tenant) -> Item:
    token = _fresh()
    item: Item = Item.objects.create(
        sku=f"SKU-{tenant.slug}-{token}",
        name=f"secret-item-{tenant.slug}-{token}",
        stock_unit="unit",
    )
    return item


def _seed_category(tenant: Tenant) -> Category:
    category: Category = Category.objects.create(name=f"secret-category-{tenant.slug}-{_fresh()}")
    return category


def _seed_supplier(tenant: Tenant) -> Supplier:
    supplier: Supplier = Supplier.objects.create(name=f"secret-supplier-{tenant.slug}-{_fresh()}")
    return supplier


def _seed_part(tenant: Tenant) -> SupplierPart:
    part: SupplierPart = SupplierPart.objects.create(
        supplier=_seed_supplier(tenant),
        item=_seed_item(tenant),
        moq=2,
        pack_size=2,
        pack_unit="box",
        lead_time_days=7,
        unit_cost="1.2500",
    )
    return part


def _seed_location(tenant: Tenant) -> Location:
    token = _fresh()
    location: Location = Location.objects.create(
        code=f"L-{token}", name=f"secret-location-{tenant.slug}-{token}"
    )
    return location


def _item_payload(_: Any) -> dict[str, Any]:
    token = _fresh()
    return {
        "sku": f"NEW-{token}",
        "name": f"new item {token}",
        "stock_unit": "bag",
        "net_content_quantity": "5.000",
        "net_content_unit": "lb",
        "min_stock": "2.500",
        "max_stock": "10.000",
        "is_active": True,
    }


def _item_payload_naming_victims_category(victim_item: Item) -> dict[str, Any]:
    with tenant_context(victim_item.tenant):
        return {**_item_payload(None), "category": _seed_category(victim_item.tenant).pk}


def _item_payload_missing_category(_: Any) -> dict[str, Any]:
    return {**_item_payload(None), "category": 10**9}


def _supplier_payload(_: Any) -> dict[str, Any]:
    return {"name": f"new supplier {_fresh()}", "is_active": True}


def _part_body(supplier_id: int, item_id: int) -> dict[str, Any]:
    return {
        "supplier": supplier_id,
        "item": item_id,
        "moq": "3.250",
        "pack_size": "4.500",
        "pack_unit": "box",
        "lead_time_days": 5,
        "unit_cost": "2.5000",
    }


def _part_payload_naming_victims_rows(victim_part: SupplierPart) -> dict[str, Any]:
    """Names the VICTIM's supplier and item: a correct endpoint refuses it for any other tenant."""
    return _part_body(victim_part.supplier_id, victim_part.item_id)


def _part_payload_missing_ids(_: Any) -> dict[str, Any]:
    return _part_body(10**9, 10**9 + 1)


def _part_payload_own(own_part: SupplierPart) -> dict[str, Any]:
    """A valid create body in the caller's own tenant: a fresh supplier and item of that tenant."""
    with tenant_context(own_part.tenant):
        supplier = _seed_supplier(own_part.tenant)
        item = _seed_item(own_part.tenant)
    return _part_body(supplier.pk, item.pk)


def _part_patch_own(own_part: SupplierPart) -> dict[str, Any]:
    """A valid PATCH/PUT body for an own part: its own supplier and item, new numbers."""
    body = _part_body(own_part.supplier_id, own_part.item_id)
    body["lead_time_days"] = 9 + uuid.uuid4().int % 50
    return body


REGISTRY.register(
    Endpoint(
        url_name="catalog:item-list",
        kind="list",
        model=Item,
        seed=_seed_item,
        marker=lambda o: o.name,
        payload=_item_payload,
        foreign_fk_payload=_item_payload_naming_victims_category,
        missing_fk_payload=_item_payload_missing_category,
        page_size_param="page_size",
        max_page_size=100,
    )
)
REGISTRY.register(
    Endpoint(
        url_name="catalog:item-detail",
        kind="detail",
        model=Item,
        seed=_seed_item,
        marker=lambda o: o.name,
        payload=_item_payload,
        foreign_fk_payload=_item_payload_naming_victims_category,
        missing_fk_payload=_item_payload_missing_category,
        deletable=False,
        not_deletable_reason=_NO_DELETE,
    )
)
REGISTRY.register(
    Endpoint(
        url_name="catalog:supplier-list",
        kind="list",
        model=Supplier,
        seed=_seed_supplier,
        marker=lambda o: o.name,
        payload=_supplier_payload,
        page_size_param="page_size",
        max_page_size=100,
    )
)
REGISTRY.register(
    Endpoint(
        url_name="catalog:supplier-detail",
        kind="detail",
        model=Supplier,
        seed=_seed_supplier,
        marker=lambda o: o.name,
        payload=_supplier_payload,
        deletable=False,
        not_deletable_reason=_NO_DELETE,
    )
)
REGISTRY.register(
    Endpoint(
        url_name="catalog:supplierpart-list",
        kind="list",
        model=SupplierPart,
        seed=_seed_part,
        marker=lambda o: o.item.sku,
        payload=_part_payload_naming_victims_rows,
        own_payload=_part_payload_own,
        foreign_fk_payload=_part_payload_naming_victims_rows,
        missing_fk_payload=_part_payload_missing_ids,
        also_snapshot=(Item, Supplier),
        page_size_param="page_size",
        max_page_size=100,
    )
)
REGISTRY.register(
    Endpoint(
        url_name="catalog:supplierpart-detail",
        kind="detail",
        model=SupplierPart,
        seed=_seed_part,
        marker=lambda o: o.item.sku,
        payload=_part_payload_naming_victims_rows,
        own_payload=_part_patch_own,
        foreign_fk_payload=_part_payload_naming_victims_rows,
        missing_fk_payload=_part_payload_missing_ids,
        also_snapshot=(Item, Supplier),
        deletable=False,
        not_deletable_reason=_NO_DELETE,
    )
)
ALLOWLIST.allow(
    "catalog:unit-list",
    "Shared reference data: the controlled list of units of measure is defined in code "
    "(catalog/units.py) and is identical for every tenant. It reads and writes no tenant-owned "
    "model, so the cross-tenant scenarios have nothing to seed or compare. It needs a signed-in "
    "member with Action.VIEW (pinned in tests/test_catalog_units.py, which also checks that the "
    "body does not change with the tenant and that no write method is routed).",
    view=catalog_views.UnitListView,
)
REGISTRY.register(
    Endpoint(
        url_name="catalog:location-list",
        kind="list",
        model=Location,
        seed=_seed_location,
        # Every tenant's default location is the same row content (MAIN / Main) by design, so it
        # cannot be a leak marker; an empty marker is skipped. The seeded rows carry unique names,
        # and the differential and own-count checks still cover the default row.
        marker=lambda o: "" if o.is_default else o.name,
        writable=False,
        read_only_reason=(
            "Locations are read only in the MVP: one default location per tenant is created "
            "with the tenant (FR-B5); there is no create, update or delete route (405)."
        ),
        page_size_param="page_size",
        max_page_size=100,
    )
)


# ---- S2-04: history (sales, purchases, stock counts, adjustments, stockout periods) ------------
#
# Every list is paginated (25 per page, 100 at most) and every body names an item and a location
# (and, for purchases, a supplier and a supplier part), so each registers page_size_param and the
# foreign_fk_payload / missing_fk_payload pair. Dates are relative to today (the API refuses dates
# beyond today + 365 days) and every seed creates its own item, so the uniqueness rules (one count
# per item, location and date; one stockout period per item, location and start) never collide.

_NO_HISTORY_DELETE = (
    "History rows are not deleted in the MVP: whether they may be is an open owner decision "
    "(design Q14); a mistake is corrected by an update or by a StockAdjustment, so DELETE is "
    "not routed (405)."
)


def _day(days_ago: int = 5) -> str:
    return (date.today() - timedelta(days=days_ago)).isoformat()


def _seed_sale(tenant: Tenant) -> Sale:
    sale: Sale = Sale.objects.create(
        date=_day(), item=_seed_item(tenant), location=_seed_location(tenant), quantity=4
    )
    return sale


def _seed_purchase(tenant: Tenant) -> Purchase:
    line = _seed_line(tenant)
    part = line.supplier_part
    purchase: Purchase = Purchase.objects.create(
        supplier=part.supplier,
        item=part.item,
        supplier_part=part,
        proposal=line.proposal,
        location=_seed_location(tenant),
        ordered_date=_day(10),
        received_date=_day(3),
        quantity=6,
        unit_cost="2.5000",
    )
    return purchase


def _seed_stock_record(tenant: Tenant) -> StockRecord:
    record: StockRecord = StockRecord.objects.create(
        as_of_date=_day(), item=_seed_item(tenant), location=_seed_location(tenant), on_hand=9
    )
    return record


def _seed_adjustment(tenant: Tenant) -> StockAdjustment:
    adjustment: StockAdjustment = StockAdjustment.objects.create(
        date=_day(),
        item=_seed_item(tenant),
        location=_seed_location(tenant),
        delta=-2,
        reason="damage",
        note="seeded",
    )
    return adjustment


def _seed_stockout(tenant: Tenant) -> StockoutPeriod:
    period: StockoutPeriod = StockoutPeriod.objects.create(
        item=_seed_item(tenant),
        location=_seed_location(tenant),
        start_date=_day(8),
        end_date=_day(6),
    )
    return period


def _history_body(kind: str, item_id: Any, location_id: Any, **ids: Any) -> dict[str, Any]:
    """A valid create/update body of the given kind naming these related ids."""
    if kind == "sale":
        return {
            "date": _day(),
            "item": item_id,
            "location": location_id,
            "quantity": "5.125",
            "unit_price": "3.2500",
        }
    if kind == "purchase":
        return {
            "supplier": ids["supplier"],
            "item": item_id,
            "supplier_part": ids["supplier_part"],
            "location": location_id,
            "ordered_date": _day(10),
            "received_date": _day(2),
            "quantity": "7.500",
            "unit_cost": "1.7500",
            **({"proposal": ids["proposal"]} if "proposal" in ids else {}),
        }
    if kind == "stockrecord":
        return {
            "as_of_date": _day(),
            "item": item_id,
            "location": location_id,
            "on_hand": "11.250",
            "source": "count",
            "is_stockout": False,
        }
    if kind == "stockadjustment":
        return {
            "date": _day(),
            "item": item_id,
            "location": location_id,
            "delta": "3.001",
            "reason": "found",
            "note": "recount",
        }
    return {
        "item": item_id,
        "location": location_id,
        "start_date": _day(8),
        "end_date": _day(4),
    }


def _row_ids(obj: Any) -> dict[str, Any]:
    return {
        "supplier": getattr(obj, "supplier_id", None),
        "supplier_part": getattr(obj, "supplier_part_id", None),
        "proposal": getattr(obj, "proposal_id", None),
    }


def _history_victim_payload(kind: str) -> Callable[[Any], dict[str, Any]]:
    """Names the VICTIM's item, location (and supplier, part): a correct endpoint refuses it."""

    def build(victim: Any) -> dict[str, Any]:
        return _history_body(kind, victim.item_id, victim.location_id, **_row_ids(victim))

    return build


def _history_missing_payload(kind: str) -> Callable[[Any], dict[str, Any]]:
    def build(_: Any) -> dict[str, Any]:
        return _history_body(
            kind,
            10**9,
            10**9 + 1,
            supplier=10**9 + 2,
            supplier_part=10**9 + 3,
            proposal=10**9 + 4,
        )

    return build


def _history_own_create(kind: str) -> Callable[[Any], dict[str, Any]]:
    """A valid create body in the caller's own tenant: a fresh item and location of that tenant."""

    def build(own: Any) -> dict[str, Any]:
        with tenant_context(own.tenant):
            if kind == "purchase":
                part = _seed_part(own.tenant)
                return _history_body(
                    kind,
                    part.item_id,
                    _seed_location(own.tenant).pk,
                    supplier=part.supplier_id,
                    supplier_part=part.pk,
                )
            return _history_body(kind, _seed_item(own.tenant).pk, _seed_location(own.tenant).pk)

    return build


def _history_own_update(kind: str) -> Callable[[Any], dict[str, Any]]:
    """A valid PATCH/PUT body for an own row: its own related rows, new numbers."""

    def build(own: Any) -> dict[str, Any]:
        body = _history_body(kind, own.item_id, own.location_id, **_row_ids(own))
        for number in ("quantity", "on_hand", "delta"):
            if number in body:
                body[number] = str(Decimal(body[number]) + 1)
        return body

    return build


def _register_history(
    kind: str,
    model: type[Any],
    seed: Callable[[Tenant], Any],
    marker: Callable[[Any], str],
    also_snapshot: tuple[type[Any], ...],
) -> None:
    common: dict[str, Any] = {
        "model": model,
        "seed": seed,
        "marker": marker,
        "payload": _history_victim_payload(kind),
        "foreign_fk_payload": _history_victim_payload(kind),
        "missing_fk_payload": _history_missing_payload(kind),
        "also_snapshot": also_snapshot,
    }
    REGISTRY.register(
        Endpoint(
            url_name=f"history:{kind}-list",
            kind="list",
            own_payload=_history_own_create(kind),
            page_size_param="page_size",
            max_page_size=100,
            **common,
        )
    )
    REGISTRY.register(
        Endpoint(
            url_name=f"history:{kind}-detail",
            kind="detail",
            own_payload=_history_own_update(kind),
            deletable=False,
            not_deletable_reason=_NO_HISTORY_DELETE,
            **common,
        )
    )


_register_history("sale", Sale, _seed_sale, lambda o: o.item.name, (Item, Location))
_register_history(
    "purchase",
    Purchase,
    _seed_purchase,
    lambda o: o.item.name,
    (Item, Location, Supplier, SupplierPart),
)
_register_history(
    "stockrecord", StockRecord, _seed_stock_record, lambda o: o.item.name, (Item, Location)
)
_register_history(
    "stockadjustment", StockAdjustment, _seed_adjustment, lambda o: o.item.name, (Item, Location)
)
_register_history(
    "stockoutperiod", StockoutPeriod, _seed_stockout, lambda o: o.item.name, (Item, Location)
)

REGISTRY.register(
    Endpoint(
        url_name="history:stockoverview-list",
        kind="list",
        model=Item,
        seed=_seed_item,
        marker=lambda o: o.name,
        writable=False,
        read_only_reason=(
            "A derived view of items and stock counts, which have their own routes for writing; "
            "no write method is routed (405). tests/test_history_api.py checks that a count of "
            "another tenant never reaches it."
        ),
        no_foreign_keys_reason="Read only: no request body names the category of an item.",
        also_snapshot=(StockRecord,),
        page_size_param="page_size",
        max_page_size=100,
    )
)


# S2-02: the MFA endpoints. Like the S2-01 views they read and write no tenant-owned model (the
# credential, recovery codes and challenges belong to the user, not to a tenant), so the generic
# scenarios do not apply. They are covered by tests/test_mfa_api.py, which includes the
# cross-tenant checks that make sense here: every endpoint acts on the caller's own user only
# (no user or tenant id is accepted), a tenant admin or another tenant's user cannot read or
# change someone else's MFA state, and the challenge token reaches no ordinary endpoint.
_MFA = (
    _NO_TENANT_DATA + "Acts only on the caller's own MFA state; covered by tests/test_mfa_api.py. "
)
ALLOWLIST.allow(
    "accounts:mfa-verify",
    _MFA + "Public by design: authorised by a single-use challenge plus a code; rate limited.",
    view=mfa_views.MfaVerifyView,
)
ALLOWLIST.allow(
    "accounts:mfa-enroll-begin",
    _MFA + "Access token or enrolment challenge; the secret is sealed at rest.",
    view=mfa_views.MfaEnrolBeginView,
)
ALLOWLIST.allow(
    "accounts:mfa-enroll-confirm",
    _MFA + "Access token or enrolment challenge; activates the caller's own MFA.",
    view=mfa_views.MfaEnrolConfirmView,
)
ALLOWLIST.allow(
    "accounts:mfa-status",
    _MFA + "Read-only; returns the caller's own MFA state.",
    view=mfa_views.MfaStatusView,
)
ALLOWLIST.allow(
    "accounts:mfa-step-up",
    _MFA + "Stamps the caller's own login with a fresh MFA proof.",
    view=mfa_views.MfaStepUpView,
)
ALLOWLIST.allow(
    "accounts:mfa-recovery-regenerate",
    _MFA + "Replaces the caller's own recovery codes; needs a fresh MFA proof.",
    view=mfa_views.MfaRecoveryCodesRegenerateView,
)
ALLOWLIST.allow(
    "accounts:mfa-disable",
    _MFA + "Turns off the caller's own MFA; needs a fresh MFA proof; refused where required.",
    view=mfa_views.MfaDisableView,
)
ALLOWLIST.allow(
    "accounts:mfa-replace-begin",
    _MFA + "Stores the caller's own new authenticator secret; fresh MFA proof and password.",
    view=mfa_views.MfaReplaceBeginView,
)
ALLOWLIST.allow(
    "accounts:mfa-replace-confirm",
    _MFA + "Switches the caller's own authenticator with a code from the new one.",
    view=mfa_views.MfaReplaceConfirmView,
)


# ---- S2-26: administrator actions on a member's MFA ----------------------------------------------
#
# POST-only actions on one membership. `assert_cannot_write` sends the valid POST body at the
# victim's membership for every role. What the generic scenarios cannot express (the own-tenant
# success, and POST answering a foreign id exactly like a missing one) is in
# tests/test_mfa_links_and_reset.py.

_ACTION_ONLY = (
    "An action, not a resource: only POST is routed (GET, PUT, PATCH and DELETE are 405). The "
    "own-tenant positive control is tests/test_mfa_links_and_reset.py."
)


def _seed_member(tenant: Tenant) -> Membership:
    # These actions need an administrator with MFA; without it every attempt would stop at the
    # step-up check, before the membership is looked up, and prove nothing about tenants.
    for admin in Membership.objects.filter(role="admin", is_active=True):
        if not mfa.is_enabled(admin.user):
            enable_mfa(admin.user)
    user = User.objects.create_user(f"secret-{tenant.slug}-{_fresh()}@example.com", PASSWORD)
    return member(user, tenant, "buyer")


for _name in ("members:mfa-enrolment-link", "members:mfa-reset"):
    REGISTRY.register(
        Endpoint(
            url_name=_name,
            kind="detail",
            model=Membership,
            seed=_seed_member,
            marker=lambda o: o.user.email,
            url_kwargs=lambda o: {"membership_id": o.pk},
            payload=lambda _: {"password": PASSWORD},
            also_snapshot=(MfaEnrolmentLink,),
            readable=False,
            writable=False,
            read_only_reason=_ACTION_ONLY,
        )
    )


# ---- S2-30: the member list ----------------------------------------------------------------------

REGISTRY.register(
    Endpoint(
        url_name="members:member-list",
        kind="list",
        model=Membership,
        seed=_seed_member,
        marker=lambda o: o.user.email,
        also_snapshot=(MfaEnrolmentLink,),
        writable=False,
        read_only_reason=(
            "Read only: only GET is routed (POST, PUT, PATCH and DELETE are 405). Managing members "
            "is S6-03."
        ),
        page_size_param="page_size",
        max_page_size=100,
        reader_roles=frozenset({Role.ADMIN}),
    )
)


# ---- S2-05: CSV and Excel import ---------------------------------------------------------------

_UPLOAD_ONLY = (
    "A job is created by uploading a file (application/octet-stream), not a JSON body, and changes "
    "only through its commit and cancel actions. The upload, its own-tenant success and its "
    "tenant checks are in tests/test_import_api.py."
)
_IMPORT_ACTION = (
    "An action, not a resource: only POST is routed. The own-tenant success, and POST answering a "
    "foreign id exactly like a missing one, are in tests/test_import_api.py."
)


def _seed_import(tenant: Tenant) -> ImportJob:
    """A checked job with a file and one rejected row, ready to be committed or cancelled."""
    token = _fresh()
    now = timezone.now()
    job: ImportJob = ImportJob.objects.create(
        entity="suppliers",
        file_name=f"secret-file-{tenant.slug}-{token}.csv",
        file_format="csv",
        file_size=5,
        file_sha256="0" * 64,
        status="ready",
        total_rows=2,
        valid_rows=1,
        invalid_rows=1,
        result_digest="0" * 64,
        created_by=member(
            User.objects.create_user(f"importer-{token}@example.com", PASSWORD), tenant, "buyer"
        ).user,
        created_at=now,
        heartbeat_at=now,
    )
    ImportFile.objects.create(job=job, content=b"bytes")
    ImportRowError.objects.create(
        job=job,
        row=2,
        column="name",
        value=f"secret-value-{job.file_name}",
        code="too_long",
        params={"max": 200},
    )
    return job


def _seed_import_error(tenant: Tenant) -> ImportRowError:
    error: ImportRowError = ImportRowError.objects.get(job=_seed_import(tenant))
    return error


REGISTRY.register(
    Endpoint(
        url_name="imports:import-list",
        kind="list",
        model=ImportJob,
        seed=_seed_import,
        marker=lambda o: o.file_name,
        writable=False,
        read_only_reason=_UPLOAD_ONLY,
        page_size_param="page_size",
        max_page_size=100,
    )
)
REGISTRY.register(
    Endpoint(
        url_name="imports:import-detail",
        kind="detail",
        model=ImportJob,
        seed=_seed_import,
        marker=lambda o: o.file_name,
        writable=False,
        read_only_reason=_UPLOAD_ONLY,
    )
)
for _name in ("imports:import-commit", "imports:import-cancel"):
    REGISTRY.register(
        Endpoint(
            url_name=_name,
            kind="detail",
            model=ImportJob,
            seed=_seed_import,
            marker=lambda o: o.file_name,
            also_snapshot=(ImportFile, Supplier),
            readable=False,
            writable=False,
            read_only_reason=_IMPORT_ACTION,
        )
    )
REGISTRY.register(
    Endpoint(
        url_name="imports:import-error-report",
        kind="detail",
        model=ImportJob,
        seed=_seed_import,
        marker=lambda o: f"secret-value-{o.file_name}",
        writable=False,
        read_only_reason="A download: only GET is routed.",
    )
)
REGISTRY.register(
    Endpoint(
        url_name="imports:importerror-list",
        kind="list",
        model=ImportRowError,
        seed=_seed_import_error,
        marker=lambda o: o.value,
        writable=False,
        read_only_reason="Written by the import check only.",
        no_foreign_keys_reason="Read only: no request body names the job of an error.",
        page_size_param="page_size",
        max_page_size=100,
    )
)
_IMPORT_STATIC = (
    "Static: the import limits and templates come from code and settings and are the same for "
    "every tenant; no tenant-owned model is read. Needs a member with Action.VIEW "
    "(tests/test_import_api.py)."
)
ALLOWLIST.allow("imports:options", _IMPORT_STATIC, view=import_views.ImportOptionsView)
ALLOWLIST.allow("imports:template", _IMPORT_STATIC, view=import_views.ImportTemplateView)


# ---- S3-07: forecast runs and alerts -------------------------------------------------------------

_RUN_ONLY = (
    "Starting a run takes no body and changes nothing by itself: a worker does. The own-tenant "
    "start and its tenant checks are in tests/test_forecast_runs.py."
)
_REPORT_ONLY = "A report of what the run stored: only GET is routed."


def _seed_run(tenant: Tenant) -> ForecastRun:
    """An ended run whose cutoff, a day of its own, is the value that must not leak."""
    now = timezone.now()
    run: ForecastRun = ForecastRun.objects.create(
        status="succeeded",
        data_cutoff=date(1900, 1, 1) + timedelta(days=uuid.uuid4().int % 36_000),
        review_period_days=7,
        created_by=member(
            User.objects.create_user(f"planner-{_fresh()}@example.com", PASSWORD), tenant, "buyer"
        ).user,
        created_at=now,
        heartbeat_at=now,
        finished_at=now,
    )
    return run


def _seed_forecast(tenant: Tenant) -> Forecast:
    token = _fresh()
    forecast: Forecast = Forecast.objects.create(
        run=_seed_run(tenant),
        item=Item.objects.create(sku=f"FC-{token}", name=f"forecast-{token}", stock_unit="unit"),
        location=Location.objects.get(is_default=True),
        data_cutoff=date(2026, 1, 4),
        tier=0,
        tier_status="INSUFFICIENT_DATA",
        tier_reasons=["BELOW_MINIMUM"],
        tier_needs=[],
        status="INSUFFICIENT_DATA",
    )
    return forecast


def _seed_alert(tenant: Tenant) -> Alert:
    alert: Alert = Alert.objects.create(
        code=Code.FORECAST_RUN_FAILED,
        params={"run": uuid.uuid4().int % 10**15 + 10**15, "reason": "stalled"},
    )
    return alert


REGISTRY.register(
    Endpoint(
        url_name="forecasts:forecastrun-list",
        kind="list",
        model=ForecastRun,
        seed=_seed_run,
        marker=lambda o: o.data_cutoff.isoformat(),
        writable=False,
        read_only_reason=_RUN_ONLY,
        page_size_param="page_size",
        max_page_size=100,
    )
)
REGISTRY.register(
    Endpoint(
        url_name="forecasts:forecastrun-detail",
        kind="detail",
        model=ForecastRun,
        seed=_seed_run,
        marker=lambda o: o.data_cutoff.isoformat(),
        writable=False,
        read_only_reason="Read only: only GET is routed.",
    )
)
REGISTRY.register(
    Endpoint(
        url_name="forecasts:forecast-detail",
        kind="detail",
        model=Forecast,
        seed=_seed_forecast,
        marker=lambda o: o.item.sku,
        writable=False,
        read_only_reason="Written by the forecast run only: only GET is routed.",
        no_foreign_keys_reason="Read only: no request body names the item of a forecast.",
    )
)
REGISTRY.register(
    Endpoint(
        url_name="forecasts:forecast-list",
        kind="list",
        model=Forecast,
        seed=_seed_forecast,
        marker=lambda o: o.item.sku,
        writable=False,
        read_only_reason="Written by the forecast run only.",
        no_foreign_keys_reason="Read only: no request body names the item of a forecast.",
        page_size_param="page_size",
        max_page_size=100,
    )
)
REGISTRY.register(
    Endpoint(
        url_name="forecasts:forecastrun-tier-report",
        kind="detail",
        model=ForecastRun,
        seed=_seed_run,
        marker=lambda o: o.data_cutoff.isoformat(),
        writable=False,
        read_only_reason=_REPORT_ONLY,
    )
)
REGISTRY.register(
    Endpoint(
        url_name="forecasts:forecastrun-tier-report-csv",
        kind="detail",
        model=Forecast,
        seed=_seed_forecast,
        marker=lambda o: o.item.sku,
        url_kwargs=lambda o: {"pk": o.run_id},
        writable=False,
        read_only_reason=_REPORT_ONLY,
        no_foreign_keys_reason="Read only: no request body names the item of a forecast.",
    )
)
REGISTRY.register(
    Endpoint(
        url_name="alerts:alert-list",
        kind="list",
        model=Alert,
        seed=_seed_alert,
        marker=lambda o: str(o.params["run"]),
        writable=False,
        read_only_reason="Written by background work only.",
        page_size_param="page_size",
        max_page_size=100,
    )
)


# ---- S4-06: categories and policy settings -------------------------------------------------------


def _category_payload(_: Any) -> dict[str, Any]:
    return {"name": f"new category {_fresh()}", "is_active": True}


def _seed_policy_settings(tenant: Tenant) -> PolicySettings:
    row: PolicySettings = PolicySettings.objects.create(
        category=_seed_category(tenant), service_level="0.900"
    )
    return row


def _policy_body(category_id: int | None) -> dict[str, Any]:
    return {
        "category": category_id,
        "service_level": f"0.{600 + uuid.uuid4().int % 300}",
        "monthly_budget_cap": "1500.00",
        "review_period_days": 14,
    }


def _seed_risk_settings(tenant: Tenant) -> RiskSettings:
    """The one row of the tenant. Its amount tells it apart, so no payload changes that."""
    row: RiskSettings = RiskSettings.objects.get()
    if row.split_amount is None:
        row.split_amount = Decimal(f"{uuid.uuid4().int % 10**11 + 10**11}.25")
        row.save()
    return row


def _change_risk_settings(row: RiskSettings) -> None:
    row.split_days = (row.split_days or 0) % 90 + 1
    row.save()


def _policy_payload_own_new(own_row: PolicySettings) -> dict[str, Any]:
    with tenant_context(own_row.tenant):
        return _policy_body(_seed_category(own_row.tenant).pk)


_KINDS: tuple[Kind, ...] = ("list", "detail")
for _kind in _KINDS:
    _is_list = _kind == "list"
    _options: dict[str, Any] = (
        {"page_size_param": "page_size", "max_page_size": 100}
        if _is_list
        else {
            "deletable": False,
            "not_deletable_reason": "No delete: deactivate a category, set a setting to null.",
        }
    )
    REGISTRY.register(
        Endpoint(
            url_name=f"catalog:category-{_kind}",
            kind=_kind,
            model=Category,
            seed=_seed_category,
            marker=lambda o: o.name,
            payload=_category_payload,
            **_options,
        )
    )
    REGISTRY.register(
        Endpoint(
            url_name=f"policies:policysettings-{_kind}",
            kind=_kind,
            model=PolicySettings,
            seed=_seed_policy_settings,
            # The row of the tenant itself has no category and is the same for every new tenant.
            marker=lambda o: o.category.name if o.category else "",
            payload=lambda o: _policy_body(o.category_id),
            own_payload=(
                _policy_payload_own_new if _is_list else lambda o: _policy_body(o.category_id)
            ),
            foreign_fk_payload=lambda o: _policy_body(o.category_id),
            missing_fk_payload=lambda _: _policy_body(10**9),
            also_snapshot=(Category,),
            writer_roles=frozenset({Role.ADMIN}),
            **_options,
        )
    )
    # S5-06: one row for each tenant, made with it, so there is nothing to create.
    REGISTRY.register(
        Endpoint(
            url_name=f"policies:risksettings-{_kind}",
            kind=_kind,
            model=RiskSettings,
            seed=_seed_risk_settings,
            marker=lambda o: str(o.split_amount),
            payload=lambda _: {"split_days": 1 + uuid.uuid4().int % 90},
            writable=not _is_list,
            read_only_reason="Every tenant has its row from the start." if _is_list else "",
            change_only_row=_change_risk_settings if _is_list else None,
            no_foreign_keys_reason="The body has only numbers.",
            writer_roles=frozenset({Role.ADMIN}),
            **_options,
        )
    )


# ---- S4-07: purchase order proposals -------------------------------------------------------------

_GENERATED = "Written only when a proposal run is generated."
_GENERATE_ONLY = (
    "Generating takes no body. The own-tenant success, the refusals and the roles are in "
    "tests/test_proposals.py."
)
_NO_IDS_IN_BODY = "Read only: no request body names another record."


def _seed_line(tenant: Tenant) -> ProposalLine:
    """A proposal with one line. The dates of its runs and the names are values of its own."""
    part = _seed_part(tenant)
    forecast_run = _seed_run(tenant)
    run: ProposalRun = ProposalRun.objects.create(
        forecast_run=forecast_run,
        as_of=forecast_run.data_cutoff,
        total_items=1,
        order_items=1,
        no_order_items=0,
        insufficient_items=0,
        failed_items=0,
        created_by=forecast_run.created_by,
    )
    plan: ItemPlan = ItemPlan.objects.create(
        run=run,
        item=part.item,
        source="forecast",
        status="ORDER",
        reason="BELOW_REORDER_POINT",
        formula_version="reorder-1",
        forecast=Forecast.objects.create(
            run=forecast_run,
            item=part.item,
            location=Location.objects.get(is_default=True),
            data_cutoff=forecast_run.data_cutoff,
            tier=0,
            tier_status="INSUFFICIENT_DATA",
            tier_reasons=["BELOW_MINIMUM"],
            tier_needs=[],
            status="INSUFFICIENT_DATA",
        ),
        supplier_part=part,
        inputs=dict.fromkeys(PlanInputsSerializer().fields),
        numbers=dict.fromkeys(PlanNumbersSerializer().fields),
    )
    line: ProposalLine = ProposalLine.objects.create(
        proposal=Proposal.objects.create(
            run=run,
            supplier=part.supplier,
            supplier_name=part.supplier.name,
            created_by=run.created_by,
            expires_at=timezone.now() + timedelta(days=7),
        ),
        plan=plan,
        item=part.item,
        supplier_part=part,
        item_sku=part.item.sku,
        item_name=part.item.name,
        stock_unit=part.item.stock_unit,
        pack_size=part.pack_size,
        pack_unit=part.pack_unit,
        quantity=4,
        unit_cost=part.unit_cost,
        explanation={"en": "x", "es": "x"},
    )
    return line


def _seed_risk_check(tenant: Tenant) -> RiskCheck:
    line = _seed_line(tenant)
    check: RiskCheck = RiskCheck.objects.create(
        proposal=line.proposal,
        line=line,
        kind="QUANTITY",
        status="INSUFFICIENT_DATA",
        severity="MEDIUM",
        reason="NO_FORECAST",
        rules_version="risk-3",
        numbers={"quantity": "4.000"},
    )
    return check


def _secret_reason(proposal: Proposal) -> str:
    return f"secret-reason-{proposal.supplier.name}"


def _seed_decided(tenant: Tenant) -> Proposal:
    """With the people and texts that the detail nests: an editor, a void approval and a
    cancellation. A second proposal has a rejection with the same text: no proposal can have both.
    """
    proposal: Proposal = _seed_line(tenant).proposal
    secret, token, now = _secret_reason(proposal), _fresh(), timezone.now()
    editor, approver = [
        member(User.objects.create_user(f"{name}-{token}@example.com", PASSWORD), tenant, role).user
        for name, role in (("editor", "buyer"), ("approver", "approver"))
    ]
    seen = content_hash(proposal.pk)
    ProposalEdit.objects.create(proposal=proposal, revision=2, edited_by=editor, edited_at=now)
    # It has no risk checks, so it is high risk.
    approve(proposal.pk, actor=approver, seen_hash=seen, justification=secret)
    Cancellation.objects.create(
        proposal=proposal,
        cancelled_from="approved",
        content_hash=seen,
        cancelled_by=editor,
        cancelled_at=now,
        reason=secret,
    )
    Placement.objects.create(
        proposal=proposal,
        order_reference=f"secret-reference-{proposal.supplier.name}",
        content_hash=seen,
        placed_by=editor,
        placed_at=now,
    )
    change_state(proposal.pk, State.CANCELLED, actor=editor, details={"reason": secret})

    rejected = _seed_line(tenant).proposal
    Rejection.objects.create(
        proposal=rejected,
        content_hash=content_hash(rejected.pk),
        rejected_by=approver,
        rejected_at=now,
        reason=secret,
    )
    change_state(rejected.pk, State.REJECTED, actor=approver)
    return proposal


_PROPOSAL_ROUTES: tuple[tuple[str, type[Any], Any, Any, tuple[Kind, ...], str], ...] = (
    (
        "proposalrun",
        ProposalRun,
        lambda t: _seed_line(t).proposal.run,
        lambda o: o.as_of.isoformat(),
        ("list", "detail"),
        _GENERATE_ONLY,
    ),
    (
        "proposal",
        Proposal,
        lambda t: _seed_line(t).proposal,
        lambda o: o.supplier.name,
        ("list",),
        _GENERATED,
    ),
    (
        "proposal",
        Proposal,
        _seed_decided,
        _secret_reason,
        ("detail",),
        _GENERATED,
    ),
    ("proposalline", ProposalLine, _seed_line, lambda o: o.item.sku, ("list",), _GENERATED),
    (
        "itemplan",
        ItemPlan,
        lambda t: _seed_line(t).plan,
        lambda o: o.item.sku,
        ("list",),
        _GENERATED,
    ),
    (
        "riskcheck",
        RiskCheck,
        _seed_risk_check,
        lambda o: o.line.item.sku,
        ("list",),
        _GENERATED,
    ),
)
for _name, _model, _seed, _marker, _kinds, _reason in _PROPOSAL_ROUTES:
    for _kind in _kinds:
        REGISTRY.register(
            Endpoint(
                url_name=f"proposals:{_name}-{_kind}",
                kind=_kind,
                model=_model,
                seed=_seed,
                marker=_marker,
                writable=False,
                read_only_reason=_reason,
                no_foreign_keys_reason=_NO_IDS_IN_BODY,
                page_size_param="page_size" if _kind == "list" else None,
                max_page_size=100 if _kind == "list" else None,
            )
        )

for _name in (
    "proposals:proposal-approve",
    "proposals:proposal-reject",
    "proposals:proposal-cancel",
    "proposals:proposal-edit",
    "proposals:proposal-mark-ordered",
):
    REGISTRY.register(
        Endpoint(
            url_name=_name,
            kind="detail",
            model=Proposal,
            seed=lambda t: _seed_line(t).proposal,
            marker=lambda o: o.supplier.name,
            also_snapshot=(
                Approval,
                Rejection,
                Cancellation,
                Placement,
                ProposalEdit,
                ProposalLine,
                RiskCheck,
            ),
            readable=False,
            writable=False,
            read_only_reason=(
                "An action: only POST is routed. The own-tenant success, the roles, and POST "
                "answering a foreign id exactly like a missing one, are in "
                "tests/test_proposal_decisions.py, test_proposal_cancel.py, "
                "test_order_pdf.py and test_proposal_edit.py."
            ),
            no_foreign_keys_reason=(
                "The body has texts, a hash and a revision or state. The line ids of an "
                "edit are of the proposal only: tests/test_proposal_edit.py."
            ),
        )
    )
REGISTRY.register(
    Endpoint(
        url_name="proposals:proposal-pdf",
        kind="detail",
        model=Proposal,
        seed=lambda t: _seed_line(t).proposal,
        marker=lambda o: o.supplier.name,
        also_snapshot=(OrderDocument,),
        readable=False,
        writable=False,
        read_only_reason=(
            "Read only, and its text is compressed. The own-tenant success, and a foreign id "
            "answered exactly like a missing one, are in tests/test_order_pdf.py."
        ),
        no_foreign_keys_reason=_NO_IDS_IN_BODY,
    )
)


# ---- S6-05: the audit log export ----------------------------------------------------------------


def _seed_audit_event(tenant: Tenant) -> AuditEvent:
    with transaction.atomic():
        return record_event(
            event_type="harness.seeded",
            actor=None,
            payload={"name": f"secret-event-{tenant.slug}-{_fresh()}"},
        )


REGISTRY.register(
    Endpoint(
        url_name="audit:export",
        kind="list",
        model=AuditEvent,
        seed=_seed_audit_event,
        marker=lambda o: o.payload["name"],
        writable=False,
        read_only_reason="The audit log is written only by record_event, never through the API.",
        unpaginated_reason="A file with the whole log: one CSV line for each event.",
        reader_roles=frozenset({Role.ADMIN}),
    )
)
