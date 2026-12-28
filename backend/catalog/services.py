from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext_lazy as _
from tenants.context import tenant_context
from tenants.models import Tenant

from .models import Category, Item, Location, Supplier, SupplierPart

DEFAULT_LOCATION_CODE = "MAIN"
DEFAULT_LOCATION_NAME = "Main"


def ensure_default_location(tenant: Tenant) -> Location:
    """Return the tenant's default Location, creating it if missing. Idempotent.

    Errors propagate; nothing is swallowed. If a non-default row already holds the
    code, the unique constraint fails loudly rather than being renamed silently.
    """
    with tenant_context(tenant):
        existing: Location | None = Location.objects.filter(is_default=True).first()
        if existing is not None:
            return existing
        created: Location = Location.objects.create(
            code=DEFAULT_LOCATION_CODE, name=DEFAULT_LOCATION_NAME, is_default=True
        )
        return created


def check_part_parents_active(item_id: int, supplier_id: int, *, reactivating: bool) -> None:
    """A supplier part may be created, or reactivated, only while its item and supplier are
    active (owner decision 2026-12-23). Edits of an existing part (cost, lead time,
    deactivation) are not checked. The item and the supplier of a part never change.

    Locks the item, then the supplier (no-key row locks, so child inserts are not
    blocked; see accounts/locking.py. Inside the caller's transaction, so a
    deactivation that races this call either commits first and is seen here, or waits until the
    part is stored). A part update already holds its own part row first, which is the same order
    purchases use (part, item, supplier). Raises django ValidationError, codes `item_inactive`
    and `supplier_inactive`, keyed by the field the client sent.
    """
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("check_part_parents_active needs an open transaction")
    errors: dict[str, ValidationError] = {}
    item = Item.objects.select_for_update(no_key=True, of=("self",)).filter(pk=item_id).first()
    supplier = (
        Supplier.objects.select_for_update(no_key=True, of=("self",)).filter(pk=supplier_id).first()
    )
    if item is not None and not item.is_active:
        message = (
            _("This item is inactive: its supplier parts cannot be reactivated.")
            if reactivating
            else _("This item is inactive: new supplier parts cannot use it.")
        )
        errors["is_active" if reactivating else "item"] = ValidationError(
            message, code="item_inactive"
        )
    if supplier is not None and not supplier.is_active and "is_active" not in errors:
        message = (
            _("This supplier is inactive: its supplier parts cannot be reactivated.")
            if reactivating
            else _("This supplier is inactive: new supplier parts cannot use it.")
        )
        errors["is_active" if reactivating else "supplier"] = ValidationError(
            message, code="supplier_inactive"
        )
    if errors:
        raise ValidationError(errors)


def check_category_active(category_id: int) -> None:
    """An item may be put in a category only while the category is active.

    Locks the category, after the item when that exists already (accounts/locking.py). Raises django
    ValidationError, code `category_inactive`.
    """
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("check_category_active needs an open transaction")
    category = Category.objects.select_for_update(no_key=True).filter(pk=category_id).first()
    if category is not None and not category.is_active:
        raise ValidationError(
            {
                "category": ValidationError(
                    _("This category is inactive: items cannot be added to it."),
                    code="category_inactive",
                )
            }
        )


class InactiveReference(ValidationError):
    """A new record of a bulk load names a row that is inactive (or gone) by now."""


def lock_active_rows(model: type[Item | Supplier | SupplierPart], ids: set[int]) -> None:
    """The bulk form of the inactive-reference checks: lock every named row and require it active.

    One no-key row lock for each, in pk order. Call it for supplier parts, then items, then
    suppliers: the order of accounts/locking.py, which the single-record checks follow too. The
    caller's transaction holds the locks, so a deactivation either is seen here or waits.
    """
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("lock_active_rows needs an open transaction")
    if not ids:
        return
    rows = (
        model.objects.select_for_update(no_key=True, of=("self",))
        .filter(pk__in=ids)
        .order_by("pk")
        .values_list("pk", "is_active")
    )
    if {pk for pk, is_active in rows if is_active} != ids:
        raise InactiveReference(
            _("The data changed: a referenced record is no longer active."), code="stale_reference"
        )
