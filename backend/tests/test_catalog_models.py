from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from catalog.models import Item, Location, Supplier, SupplierPart
from catalog.services import ensure_default_location
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from tenants.context import tenant_context
from tenants.exceptions import TenantContextMissing, TenantMismatch
from tenants.models import Tenant

pytestmark = pytest.mark.django_db


@pytest.fixture
def tenant_a() -> Tenant:
    return Tenant.objects.create(name="A", slug="a")


@pytest.fixture
def tenant_b() -> Tenant:
    return Tenant.objects.create(name="B", slug="b")


def make_part(**overrides: Any) -> SupplierPart:
    supplier = Supplier.objects.create(name="S")
    item = Item.objects.create(sku="X", name="X", stock_unit="unit")
    fields: dict[str, Any] = {
        "supplier": supplier,
        "item": item,
        "moq": 10,
        "pack_size": 5,
        "pack_unit": "box",
        "lead_time_days": 7,
        "unit_cost": Decimal("1.2345"),
    }
    fields.update(overrides)
    return SupplierPart(**fields)


def test_default_location_created_with_tenant(tenant_a: Tenant) -> None:
    with tenant_context(tenant_a):
        locs = list(Location.objects.all())
    assert len(locs) == 1 and locs[0].is_default


def test_default_location_idempotent(tenant_a: Tenant) -> None:
    first = ensure_default_location(tenant_a)
    second = ensure_default_location(tenant_a)
    assert first.pk == second.pk
    with tenant_context(tenant_a):
        assert Location.objects.count() == 1
    tenant_a.save()  # re-saving an existing tenant does not create another
    with tenant_context(tenant_a):
        assert Location.objects.count() == 1


def test_default_location_failure_is_loud(tenant_a: Tenant) -> None:
    with tenant_context(tenant_a):
        Location.objects.all().delete()
        Location.objects.create(code="MAIN", name="other")  # blocks the default code
    with pytest.raises(IntegrityError), transaction.atomic():
        ensure_default_location(tenant_a)


def test_only_one_default_per_tenant(tenant_a: Tenant) -> None:
    with tenant_context(tenant_a), pytest.raises(IntegrityError), transaction.atomic():
        Location.objects.create(code="SECOND", name="Second", is_default=True)


def test_locations_isolated_between_tenants(tenant_a: Tenant, tenant_b: Tenant) -> None:
    with tenant_context(tenant_a):
        a_pks = set(Location.objects.values_list("pk", flat=True))
    with tenant_context(tenant_b):
        assert not a_pks & set(Location.objects.values_list("pk", flat=True))
        assert Location.objects.filter(pk__in=a_pks).count() == 0


def test_sku_unique_per_tenant_but_reusable(tenant_a: Tenant, tenant_b: Tenant) -> None:
    with tenant_context(tenant_a):
        Item.objects.create(sku="S1", name="a", stock_unit="unit")
        with pytest.raises(IntegrityError), transaction.atomic():
            Item.objects.create(sku="S1", name="dup", stock_unit="unit")
    with tenant_context(tenant_b):
        Item.objects.create(sku="S1", name="b", stock_unit="unit")


def test_context_required() -> None:
    with pytest.raises(TenantContextMissing):
        Item.objects.all()


def test_items_supplier_isolated(tenant_a: Tenant, tenant_b: Tenant) -> None:
    with tenant_context(tenant_a):
        item = Item.objects.create(sku="S1", name="a", stock_unit="unit")
        sup = Supplier.objects.create(name="Acme")
    with tenant_context(tenant_b):
        assert not Item.objects.filter(pk=item.pk).exists()
        assert not Supplier.objects.filter(pk=sup.pk).exists()


def test_valid_part_passes_full_clean(tenant_a: Tenant) -> None:
    with tenant_context(tenant_a):
        part = make_part()
        part.full_clean(exclude=["tenant"])
        part.save()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("moq", 0),
        ("pack_size", 0),
        ("lead_time_days", -1),
        ("unit_cost", Decimal("-0.01")),
    ],
)
def test_part_validation_and_constraint(tenant_a: Tenant, field: str, value: Any) -> None:
    with tenant_context(tenant_a):
        part = make_part(**{field: value})
        with pytest.raises(ValidationError) as exc:
            part.full_clean(exclude=["tenant"])
        assert field in exc.value.message_dict
        # bypass validators: the DB constraint must still refuse it
        with pytest.raises((IntegrityError, OverflowError)), transaction.atomic():
            part.save()


def test_zero_lead_time_and_cost_allowed(tenant_a: Tenant) -> None:
    with tenant_context(tenant_a):
        part = make_part(lead_time_days=0, unit_cost=Decimal("0"))
        part.full_clean(exclude=["tenant"])
        part.save()


def test_item_has_no_pack_size() -> None:
    """The supplier pack lives on SupplierPart (S2-21); the ambiguous Item.pack_size is gone."""
    assert "pack_size" not in {f.name for f in Item._meta.get_fields()}
    assert "unit_of_measure" not in {f.name for f in Item._meta.get_fields()}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("stock_unit", "kilo"),  # not a code of the list
        ("stock_unit", "KG"),  # case-sensitive
        ("stock_unit", ""),
        ("net_content_unit", "box"),  # packaging is not a weight or volume
        ("net_content_unit", "unit"),
    ],
)
def test_item_unit_codes_are_validated_and_enforced_by_the_database(
    tenant_a: Tenant, field: str, value: str
) -> None:
    values: dict[str, Any] = {"stock_unit": "unit", "net_content_quantity": Decimal("1")}
    values["net_content_unit"] = "kg"
    values[field] = value
    with tenant_context(tenant_a):
        item = Item(sku="U", name="u", **values)
        with pytest.raises(ValidationError) as exc:
            item.full_clean(exclude=["tenant"])
        assert field in exc.value.message_dict
        with pytest.raises(IntegrityError), transaction.atomic():
            item.save()


@pytest.mark.parametrize(
    ("quantity", "unit", "valid"),
    [
        (None, None, True),
        (Decimal("5"), "lb", True),
        (Decimal("0.001"), "ml", True),
        (Decimal("5"), None, False),
        (None, "lb", False),
        (Decimal("0"), "lb", False),
        (Decimal("-1"), "lb", False),
    ],
)
def test_item_net_content_is_both_or_neither_and_positive(
    tenant_a: Tenant, quantity: Decimal | None, unit: str | None, valid: bool
) -> None:
    with tenant_context(tenant_a):
        item = Item(
            sku="N",
            name="n",
            stock_unit="bag",
            net_content_quantity=quantity,
            net_content_unit=unit,
        )
        if valid:
            item.full_clean(exclude=["tenant"])
            item.save()
            return
        with pytest.raises(ValidationError):
            item.full_clean(exclude=["tenant"])
        with pytest.raises(IntegrityError), transaction.atomic():
            item.save()


@pytest.mark.parametrize("value", ["kilo", "unit", "BOX", ""])
def test_part_pack_unit_must_be_a_packaging_unit(tenant_a: Tenant, value: str) -> None:
    with tenant_context(tenant_a):
        part = make_part(pack_unit=value)
        with pytest.raises(ValidationError) as exc:
            part.full_clean(exclude=["tenant"])
        assert "pack_unit" in exc.value.message_dict
        with pytest.raises(IntegrityError), transaction.atomic():
            part.save()


def test_part_is_active_by_default(tenant_a: Tenant) -> None:
    with tenant_context(tenant_a):
        part = make_part()
        part.save()
        assert part.is_active is True


def test_unit_cost_is_decimal_exact(tenant_a: Tenant) -> None:
    with tenant_context(tenant_a):
        part = make_part(unit_cost=Decimal("0.1000"))
        part.save()
        part.refresh_from_db()
        assert isinstance(part.unit_cost, Decimal) and part.unit_cost == Decimal("0.1000")


def test_one_part_per_supplier_item(tenant_a: Tenant) -> None:
    with tenant_context(tenant_a):
        part = make_part()
        part.save()
        dup = SupplierPart(
            supplier=part.supplier,
            item=part.item,
            moq=1,
            pack_size=1,
            pack_unit="box",
            lead_time_days=1,
            unit_cost=Decimal("1"),
        )
        with pytest.raises(IntegrityError), transaction.atomic():
            dup.save()


def test_cross_tenant_fk_refused(tenant_a: Tenant, tenant_b: Tenant) -> None:
    with tenant_context(tenant_a):
        foreign_item = Item.objects.create(sku="F", name="f", stock_unit="unit")
    with tenant_context(tenant_b):
        sup = Supplier.objects.create(name="B-sup")
        part = SupplierPart(
            supplier=sup,
            item_id=foreign_item.pk,
            moq=1,
            pack_size=1,
            pack_unit="box",
            lead_time_days=1,
            unit_cost=Decimal("1"),
        )
        with pytest.raises(TenantMismatch):
            part.save()
        with pytest.raises(TenantMismatch):
            SupplierPart.objects.bulk_create([part])
