"""History record services (FR-B2, FR-B4, FR-B5): the single place records are created and changed.

The API (S2-04) and, later, the import engine (S2-05) both go through `create_record` and
`validate_record`, so the model rules (validators, `clean()`, CheckConstraints, uniqueness) are
checked in one place. The default location is applied ONLY here, and only when the caller asks
for it explicitly. Nothing is defaulted or corrected silently.

For bulk loads (S2-05) `bulk_create` is the supported path; it must validate each row with
`validate_record` first. Do not use `bulk_update` on foreign-key columns (S1-05 review) and do
not write the audit event inside a transaction that may roll back after a failed audit write.
"""

from __future__ import annotations

from typing import Any

from catalog.models import Item, Location, SupplierPart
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
    purchase: Any, *, previous_item_id: int | None = None, previous_part_id: int | None = None
) -> None:
    """New purchases may not reference an inactive item or supplier part (owner, 2026-12-23).

    The rule is about NEW references only: `previous_*` are the item and supplier part the row
    already had (None for a create). An unchanged reference is not checked, so a purchase whose
    item was deactivated later can still be edited (received date, quantity).

    Race: the related rows are read with a row lock (select_for_update), in a fixed order (item,
    then part), inside the caller's transaction. Deactivation (an update through the catalog API)
    takes the same row lock before it writes and never holds two catalog rows (no lock cycle), so
    one of the two goes first: either the deactivation commits first and the purchase sees is_active=false and is
    refused, or the purchase holds the lock, the deactivation waits, and then the purchase is already stored.
    The check needs an open transaction, so a caller outside one fails loudly.
    Raises django ValidationError with codes `item_inactive` and `supplier_part_inactive`.
    """
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("check_purchase_references needs an open transaction")
    errors: dict[str, ValidationError] = {}
    if purchase.item_id is not None and purchase.item_id != previous_item_id:
        item = Item.objects.select_for_update(of=("self",)).filter(pk=purchase.item_id).first()
        if item is not None and not item.is_active:
            errors["item"] = ValidationError(
                _("This item is inactive: new purchases cannot use it."), code="item_inactive"
            )
    if purchase.supplier_part_id is not None and purchase.supplier_part_id != previous_part_id:
        part = (
            SupplierPart.objects.select_for_update(of=("self",))
            .filter(pk=purchase.supplier_part_id)
            .first()
        )
        if part is not None and not part.is_active:
            errors["supplier_part"] = ValidationError(
                _("This supplier part is inactive: new purchases cannot use it."),
                code="supplier_part_inactive",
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
