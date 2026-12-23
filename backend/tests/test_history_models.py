from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from catalog.models import Item, Location, Supplier, SupplierPart
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from history.models import Purchase, Sale, StockAdjustment, StockoutPeriod, StockRecord
from history.services import DefaultLocationMissing, create_record, get_default_location
from tenants.context import tenant_context
from tenants.exceptions import TenantMismatch
from tenants.models import Tenant

pytestmark = pytest.mark.django_db

D1, D2, D3 = date(2026, 1, 5), date(2026, 1, 12), date(2026, 1, 19)


@pytest.fixture
def tenant_a() -> Tenant:
    return Tenant.objects.create(name="A", slug="a")


@pytest.fixture
def tenant_b() -> Tenant:
    return Tenant.objects.create(name="B", slug="b")


def base(tenant: Tenant) -> dict[str, Any]:
    """Create master data inside the tenant; returns item, location, supplier, part."""
    with tenant_context(tenant):
        item = Item.objects.create(sku="X", name="X", stock_unit="unit")
        supplier = Supplier.objects.create(name="S")
        part = SupplierPart.objects.create(
            supplier=supplier,
            item=item,
            pack_unit="box",
            lead_time_days=3,
            unit_cost=Decimal("1"),
        )
        return {
            "item": item,
            "location": get_default_location(),
            "supplier": supplier,
            "part": part,
        }


def sale(b: dict[str, Any], **kw: Any) -> Sale:
    f: dict[str, Any] = {"date": D1, "item": b["item"], "location": b["location"], "quantity": 2}
    f.update(kw)
    return Sale(**f)


def purchase(b: dict[str, Any], **kw: Any) -> Purchase:
    f: dict[str, Any] = {
        "supplier": b["supplier"],
        "item": b["item"],
        "location": b["location"],
        "ordered_date": D1,
        "quantity": 5,
        "unit_cost": Decimal("2"),
    }
    f.update(kw)
    return Purchase(**f)


def stock(b: dict[str, Any], **kw: Any) -> StockRecord:
    f: dict[str, Any] = {
        "as_of_date": D1,
        "item": b["item"],
        "location": b["location"],
        "on_hand": 4,
    }
    f.update(kw)
    return StockRecord(**f)


def test_valid_records_save(tenant_a: Tenant) -> None:
    b = base(tenant_a)
    with tenant_context(tenant_a):
        for obj in (sale(b), purchase(b, supplier_part=b["part"]), stock(b)):
            obj.full_clean()
            obj.save()
        assert Sale.objects.count() == 1 and Purchase.objects.count() == 1


@pytest.mark.parametrize("q", [0, -1])
def test_sale_quantity_must_be_positive(tenant_a: Tenant, q: int) -> None:
    b = base(tenant_a)
    with tenant_context(tenant_a):
        with pytest.raises(ValidationError):
            sale(b, quantity=q).full_clean()
        with pytest.raises(IntegrityError), transaction.atomic():
            Sale.objects.bulk_create([sale(b, quantity=q)])


def test_sale_negative_price_rejected(tenant_a: Tenant) -> None:
    b = base(tenant_a)
    with tenant_context(tenant_a):
        with pytest.raises(ValidationError):
            sale(b, unit_price=Decimal("-1")).full_clean()
        with pytest.raises(IntegrityError), transaction.atomic():
            Sale.objects.bulk_create([sale(b, unit_price=Decimal("-1"))])


def test_purchase_rules(tenant_a: Tenant) -> None:
    b = base(tenant_a)
    with tenant_context(tenant_a):
        bad = purchase(b, received_date=date(2026, 1, 1))
        with pytest.raises(ValidationError):
            bad.full_clean()
        with pytest.raises(IntegrityError), transaction.atomic():
            Purchase.objects.bulk_create([bad])
        purchase(b, received_date=D1).full_clean()  # same day is allowed
        with pytest.raises(ValidationError):
            purchase(b, quantity=0).full_clean()
        with pytest.raises(IntegrityError), transaction.atomic():
            Purchase.objects.bulk_create([purchase(b, quantity=0)])
        with pytest.raises(IntegrityError), transaction.atomic():
            Purchase.objects.bulk_create([purchase(b, unit_cost=Decimal("-1"))])


def test_purchase_part_must_match_supplier_and_item(tenant_a: Tenant) -> None:
    b = base(tenant_a)
    with tenant_context(tenant_a):
        other = Supplier.objects.create(name="Other")
        with pytest.raises(ValidationError):
            purchase(b, supplier=other, supplier_part=b["part"]).full_clean()


def test_stock_on_hand_never_negative(tenant_a: Tenant) -> None:
    b = base(tenant_a)
    with tenant_context(tenant_a):
        with pytest.raises(ValidationError):
            stock(b, on_hand=-1).full_clean()
        with pytest.raises(IntegrityError), transaction.atomic():
            StockRecord.objects.bulk_create([stock(b, on_hand=-1)])
        with pytest.raises(ValidationError):
            stock(b, source="bogus").full_clean()


def test_stock_unique_per_item_location_date(tenant_a: Tenant) -> None:
    b = base(tenant_a)
    with tenant_context(tenant_a):
        stock(b).save()
        with pytest.raises(IntegrityError), transaction.atomic():
            stock(b).save()
        stock(b, as_of_date=D2).save()


def test_adjustment_negative_allowed_zero_not(tenant_a: Tenant) -> None:
    b = base(tenant_a)

    def adj(delta: int) -> StockAdjustment:
        return StockAdjustment(
            date=D1, item=b["item"], location=b["location"], delta=delta, reason="loss"
        )

    with tenant_context(tenant_a):
        adj(-3).full_clean()
        adj(-3).save()
        adj(4).save()
        with pytest.raises(ValidationError):
            adj(0).full_clean()
        with pytest.raises(IntegrityError), transaction.atomic():
            StockAdjustment.objects.bulk_create([adj(0)])
        bad = adj(1)
        bad.reason = "nope"
        with pytest.raises(ValidationError):
            bad.full_clean()


def test_stockout_design_flag_and_period(tenant_a: Tenant) -> None:
    """Flag on a count and explicit periods both distinguish stockout from no demand."""
    b = base(tenant_a)
    with tenant_context(tenant_a):
        stock(b, on_hand=0, is_stockout=True).save()
        open_p = StockoutPeriod(
            item=b["item"], location=b["location"], start_date=D2, end_date=None
        )
        open_p.full_clean()
        open_p.save()
        StockoutPeriod(item=b["item"], location=b["location"], start_date=D1, end_date=D1).save()
        assert StockRecord.objects.filter(is_stockout=True).count() == 1
        assert list(StockoutPeriod.objects.filter(end_date__isnull=True)) == [open_p]
        assert [p.start_date for p in StockoutPeriod.objects.all()] == [D1, D2]
        bad = StockoutPeriod(item=b["item"], location=b["location"], start_date=D3, end_date=D2)
        with pytest.raises(ValidationError):
            bad.full_clean()
        with pytest.raises(IntegrityError), transaction.atomic():
            StockoutPeriod.objects.bulk_create([bad])
        with pytest.raises(IntegrityError), transaction.atomic():
            StockoutPeriod(item=b["item"], location=b["location"], start_date=D2).save()


def test_time_series_ordering(tenant_a: Tenant) -> None:
    b = base(tenant_a)
    with tenant_context(tenant_a):
        for d in (D3, D1, D2):
            sale(b, date=d).save()
            stock(b, as_of_date=d).save()
            purchase(b, ordered_date=d).save()
        assert [s.date for s in Sale.objects.all()] == [D1, D2, D3]
        assert [s.as_of_date for s in StockRecord.objects.all()] == [D1, D2, D3]
        assert [p.ordered_date for p in Purchase.objects.all()] == [D1, D2, D3]
        got = Sale.objects.filter(item=b["item"], location=b["location"], date__gte=D2)
        assert [s.date for s in got] == [D2, D3]


def test_cross_tenant_isolation(tenant_a: Tenant, tenant_b: Tenant) -> None:
    ba, bb = base(tenant_a), base(tenant_b)
    with tenant_context(tenant_a):
        sale(ba).save()
        stock(ba).save()
    with tenant_context(tenant_b):
        assert Sale.objects.count() == 0 and StockRecord.objects.count() == 0
        stock(bb).save()  # same item/location/date key is fine in another tenant
        assert StockRecord.objects.count() == 1


def test_cross_tenant_fk_refused(tenant_a: Tenant, tenant_b: Tenant) -> None:
    ba, bb = base(tenant_a), base(tenant_b)
    with tenant_context(tenant_b):
        with pytest.raises(TenantMismatch):
            sale(bb, item=ba["item"]).save()
        with pytest.raises(TenantMismatch):
            sale(bb, location=ba["location"]).save()
        with pytest.raises(TenantMismatch):
            purchase(bb, supplier=ba["supplier"]).save()
        with pytest.raises(TenantMismatch):
            Sale.objects.bulk_create([sale(bb, item=ba["item"])])
        with pytest.raises(TenantMismatch):
            StockoutPeriod(item=ba["item"], location=bb["location"], start_date=D1).save()


def test_location_required_unless_explicit_default(tenant_a: Tenant) -> None:
    b = base(tenant_a)
    with tenant_context(tenant_a):
        with pytest.raises(ValueError):
            create_record(Sale, date=D1, item=b["item"], quantity=1)
        with pytest.raises(ValueError):
            create_record(
                Sale,
                date=D1,
                item=b["item"],
                quantity=1,
                location=b["location"],
                use_default_location=True,
            )
        s = create_record(Sale, date=D1, item=b["item"], quantity=1, use_default_location=True)
        assert s.location_id == b["location"].pk
        with pytest.raises(ValidationError):
            create_record(Sale, date=D1, item=b["item"], quantity=0, use_default_location=True)
        with pytest.raises(IntegrityError):
            Sale(date=D1, item=b["item"], quantity=1).save()  # no location at DB level


def test_default_location_missing_is_loud(tenant_a: Tenant) -> None:
    b = base(tenant_a)
    with tenant_context(tenant_a):
        Location.objects.all().update(is_default=False)
        with pytest.raises(DefaultLocationMissing):
            create_record(Sale, date=D1, item=b["item"], quantity=1, use_default_location=True)
