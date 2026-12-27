"""History record services (FR-B2, FR-B4, FR-B5): the single place records are created and changed.

The API (S2-04) and, later, the import engine (S2-05) both go through `create_record` and
`validate_record`, so the model rules (validators, `clean()`, CheckConstraints, uniqueness) are
checked in one place. The default location is applied ONLY here, and only when the caller asks
for it explicitly. Nothing is defaulted or corrected silently.

For bulk loads (S2-05) `bulk_create` is the supported path; it must pass every row through
`validate_new_records` first. Do not use `bulk_update` on foreign-key columns (S1-05 review) and do
not write the audit event inside a transaction that may roll back after a failed audit write.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from catalog.models import Item, Location, Supplier, SupplierPart
from catalog.services import lock_active_rows
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils.translation import gettext_lazy as _
from tenants.context import get_current_tenant
from tenants.models import TenantOwnedModel


class DefaultLocationMissing(Exception):
    """The current tenant has no default Location, so none can be applied."""


class LocationRuleError(ValueError):
    """The location rule (FR-B5) was broken. `code` is a stable machine-readable reason."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def get_default_location() -> Location:
    """The current tenant's default Location. Needs an active tenant_context."""
    location: Location | None = Location.objects.filter(is_default=True).first()
    if location is None:
        raise DefaultLocationMissing("The tenant has no default location.")
    return location


def resolve_location(location: Location | None, use_default_location: bool) -> Location:
    """The location a record will carry: the one given, or the default if explicitly asked.

    Exactly one of the two must be given. Raises LocationRuleError (`location_conflict` or
    `location_required`) or DefaultLocationMissing; never picks a location by itself.
    """
    if use_default_location:
        if location is not None:
            raise LocationRuleError(
                "location_conflict",
                "Pass either a location or use_default_location, not both.",
            )
        return get_default_location()
    if location is None:
        raise LocationRuleError(
            "location_required",
            "A location is required (or pass use_default_location=True).",
        )
    return location


def check_purchase_references(
    purchase: Any,
    *,
    previous_item_id: int | None = None,
    previous_part_id: int | None = None,
    previous_supplier_id: int | None = None,
) -> None:
    """New purchases may not use an inactive item, supplier part or supplier (owner, 2026-12-23).

    The rule is about NEW references only: `previous_*` are the item, supplier part and supplier
    the row already had (None for a create). An unchanged reference is not checked, so a
    purchase whose item was deactivated later can still be edited (received date, quantity).
    The supplier is also checked when the supplier part is new, because that part's supplier is
    the purchase's supplier.

    Race: the related rows are read with a no-key row lock (select_for_update with
    no_key=True: it must not conflict with the key-share lock that a child insert, such as
    a sale or a stock record of the item, takes; see accounts/locking.py), inside the caller's
    transaction, always in the order supplier part, item, supplier (the catalog checks for a new
    supplier part use item, supplier, and a part update already holds its own part first, so the
    order is the same everywhere). Deactivation (an update through the catalog API) takes the
    same row lock before it writes and holds one catalog row, so one of the two goes first.
    Either the deactivation commits first and the purchase sees is_active=false and is refused,
    or the purchase holds the lock, the deactivation waits, and the purchase is already stored.
    The check needs an open transaction, so a caller outside one fails loudly.
    Raises django ValidationError with codes `supplier_part_inactive`, `item_inactive` and
    `supplier_inactive`.
    """
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("check_purchase_references needs an open transaction")
    errors: dict[str, ValidationError] = {}
    new_part = (
        purchase.supplier_part_id is not None and purchase.supplier_part_id != previous_part_id
    )
    if new_part:
        part = (
            SupplierPart.objects.select_for_update(no_key=True, of=("self",))
            .filter(pk=purchase.supplier_part_id)
            .first()
        )
        if part is not None and not part.is_active:
            errors["supplier_part"] = ValidationError(
                _("This supplier part is inactive: new purchases cannot use it."),
                code="supplier_part_inactive",
            )
    if purchase.item_id is not None and purchase.item_id != previous_item_id:
        item = (
            Item.objects.select_for_update(no_key=True, of=("self",))
            .filter(pk=purchase.item_id)
            .first()
        )
        if item is not None and not item.is_active:
            errors["item"] = ValidationError(
                _("This item is inactive: new purchases cannot use it."), code="item_inactive"
            )
    if purchase.supplier_id is not None and (
        purchase.supplier_id != previous_supplier_id or new_part
    ):
        supplier = (
            Supplier.objects.select_for_update(no_key=True, of=("self",))
            .filter(pk=purchase.supplier_id)
            .first()
        )
        if supplier is not None and not supplier.is_active:
            errors["supplier"] = ValidationError(
                _("This supplier is inactive: new purchases cannot use it."),
                code="supplier_inactive",
            )
    if errors:
        raise ValidationError(errors)


def validate_record(obj: models.Model) -> None:
    """Run every model rule (validators, clean(), constraints, uniqueness). Raises
    django.core.exceptions.ValidationError. Shared by create, update and the import.

    The tenant is filled from the active tenant context first: Django skips a uniqueness
    constraint that includes a column that is still empty, so without it a duplicate would only
    be found by the database."""
    if isinstance(obj, TenantOwnedModel) and obj.tenant_id is None:
        obj.tenant_id = get_current_tenant().pk
    obj.full_clean(validate_unique=True, validate_constraints=True)
    # Imported late: history.models imports the catalog, and this module is imported by it.
    from .models import Purchase

    if isinstance(obj, Purchase) and obj._state.adding:
        check_purchase_references(obj)  # a new row: every reference is new


RELATIONS = frozenset({"tenant", "item", "supplier", "supplier_part", "location"})


def validate_new_records(objs: Sequence[TenantOwnedModel]) -> None:
    """`validate_record` for the NEW rows of one bulk load, without its queries per row.

    `validate_record` costs three to six queries for each row, minutes for a large file. Here every
    row gets the same field validators and `clean()`; the rest is checked for the whole set:

    * inactive references, by locking the rows that new purchases and supplier parts name;
    * foreign keys, by the tenant-scoped `bulk_create`, which refuses a row of another tenant;
    * CheckConstraints and uniqueness, by the database on insert (each has its constraint).

    Raises ValidationError; an inactive reference is `catalog.services.InactiveReference`. The
    caller must insert the rows in the same transaction.
    """
    from .models import Purchase

    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("validate_new_records needs an open transaction")
    tenant_id = get_current_tenant().pk
    for obj in objs:
        if not obj._state.adding:
            raise ValueError("validate_new_records is for new rows only")
        if obj.tenant_id is None:
            obj.tenant_id = tenant_id
        obj.clean_fields(exclude=RELATIONS)
        obj.clean()
    checked = [obj for obj in objs if isinstance(obj, Purchase | SupplierPart)]
    lock_active_rows(
        SupplierPart,
        {
            obj.supplier_part_id
            for obj in checked
            if isinstance(obj, Purchase) and obj.supplier_part_id is not None
        },
    )
    lock_active_rows(Item, {obj.item_id for obj in checked})
    lock_active_rows(Supplier, {obj.supplier_id for obj in checked})


def create_record[M: models.Model](
    model: type[M], *, use_default_location: bool = False, **fields: Any
) -> M:
    """Create a history record, validated.

    A record without a location is refused unless the caller passes
    use_default_location=True, in which case the tenant default is applied. Passing
    both a location and use_default_location is a contradiction and is refused.
    """
    fields["location"] = resolve_location(fields.get("location"), use_default_location)
    obj = model(**fields)
    validate_record(obj)
    obj.save()
    return obj
