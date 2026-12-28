"""S4-06 (FR-D2): settings by tenant and category, inherited, admin only, audited.

Reads and writes across tenants are in the production registry (tests/harness/endpoints.py)."""

from __future__ import annotations

from dataclasses import fields
from decimal import Decimal
from importlib import import_module
from typing import Any

import pytest
from audit.models import AuditEvent
from catalog.models import Category, Item
from django.db import IntegrityError, connection, transaction
from django.db.migrations.loader import MigrationLoader
from django.urls import reverse
from forecasts.models import Forecast, ForecastRun
from policies.models import PolicySettings
from policies.services import Setting, Source, load_policies
from tenants.context import tenant_context

from tests.harness.world import World
from tests.test_forecast_runs import make_item, start

LIST = "policies:policysettings-list"
DETAIL = "policies:policysettings-detail"


def call(world: World, method: str, url: str, body: Any = None, role: str = "admin") -> Any:
    api = World.client_for(world.a.users[role])
    return getattr(api, method)(url, body, format="json")


def patch(world: World, row: PolicySettings, **body: Any) -> Any:
    return call(world, "patch", reverse(DETAIL, kwargs={"pk": row.pk}), body)


def code(response: Any, field: str) -> str:
    assert response.status_code == 400, response.content
    result: str = response.json()["errors"][field][0]["code"]
    return result


@pytest.fixture
def tenant_row(world: World) -> PolicySettings:
    with tenant_context(world.a.tenant):
        row: PolicySettings = PolicySettings.objects.get(category=None)
        return row


@pytest.fixture
def food(world: World) -> Category:
    with tenant_context(world.a.tenant):
        category: Category = Category.objects.create(name="Food")
        return category


# ---- inheritance ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "default", "of_tenant", "of_category"),
    [
        ("service_level", Decimal("0.950"), Decimal("0.900"), Decimal("0.980")),
        ("monthly_budget_cap", None, Decimal("5000.00"), Decimal("800.00")),
        ("review_period_days", 7, 14, 3),
    ],
)
def test_each_setting_is_inherited_by_itself(
    world: World,
    food: Category,
    tenant_row: PolicySettings,
    name: str,
    default: Any,
    of_tenant: Any,
    of_category: Any,
) -> None:
    def resolved(category_id: int | None) -> Setting[Any]:
        setting: Setting[Any] = getattr(load_policies().for_category(category_id), name)
        return setting

    with tenant_context(world.a.tenant):
        assert resolved(food.pk) == resolved(None) == Setting(default, Source.DEFAULT)

        PolicySettings.objects.filter(pk=tenant_row.pk).update(**{name: of_tenant})
        assert resolved(food.pk) == resolved(None) == Setting(of_tenant, Source.TENANT)

        own = PolicySettings.objects.create(category=food)  # a row that sets nothing
        assert resolved(food.pk) == Setting(of_tenant, Source.TENANT)

        PolicySettings.objects.filter(pk=own.pk).update(**{name: of_category})
        assert resolved(food.pk) == Setting(of_category, Source.CATEGORY)
        assert resolved(None) == Setting(of_tenant, Source.TENANT)

        policy = load_policies().for_category(food.pk)
        others = {field.name for field in fields(policy)} - {name}
        assert {getattr(policy, other).source for other in others} == {Source.DEFAULT}
    with tenant_context(world.b.tenant):
        assert resolved(None) == Setting(default, Source.DEFAULT)


def test_settings_load_in_one_query(
    world: World, food: Category, django_assert_num_queries: Any
) -> None:
    with tenant_context(world.a.tenant):
        PolicySettings.objects.create(category=food)
        with django_assert_num_queries(1):
            policies = load_policies()
            for category_id in (None, food.pk, 10**9):
                policies.for_category(category_id)


# ---- the API -------------------------------------------------------------------------------------


def test_the_answer_shows_own_and_effective_values(
    world: World, food: Category, tenant_row: PolicySettings
) -> None:
    changed = patch(world, tenant_row, service_level="0.9", monthly_budget_cap="5000")
    assert changed.status_code == 200, changed.content
    assert changed.json()["effective"]["service_level"] == {"value": "0.900", "source": "tenant"}

    created = call(world, "post", reverse(LIST), {"category": food.pk, "review_period_days": 14})
    assert created.status_code == 201, created.content
    assert created.json() == {
        "id": created.json()["id"],
        "category": food.pk,
        "category_name": "Food",
        "service_level": None,
        "monthly_budget_cap": None,
        "review_period_days": 14,
        "proposal_expiry_days": None,
        "effective": {
            "service_level": {"value": "0.900", "source": "tenant"},
            "monthly_budget_cap": {"value": "5000.00", "source": "tenant"},
            "review_period_days": {"value": 14, "source": "category"},
            "proposal_expiry_days": {"value": 7, "source": "default"},
        },
    }
    rows = call(world, "get", reverse(LIST), role="viewer").json()["results"]
    assert [row["category_name"] for row in rows] == [None, "Food"]
    assert rows[0]["effective"]["review_period_days"] == {"value": 7, "source": "default"}

    cleared = patch(world, tenant_row, service_level=None).json()["effective"]
    assert cleared["service_level"] == {"value": "0.950", "source": "default"}


@pytest.mark.parametrize("role", ["buyer", "approver", "viewer"])
def test_only_an_admin_changes_settings(
    world: World, food: Category, tenant_row: PolicySettings, role: str
) -> None:
    url = reverse(DETAIL, kwargs={"pk": tenant_row.pk})
    assert call(world, "get", url, role=role).status_code == 200
    assert call(world, "patch", url, {"review_period_days": 1}, role).status_code == 403
    assert call(world, "put", url, {"category": None}, role).status_code == 403
    assert call(world, "post", reverse(LIST), {"category": food.pk}, role).status_code == 403
    assert call(world, "delete", url).status_code == 405
    with tenant_context(world.a.tenant):
        assert PolicySettings.objects.get().review_period_days is None


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"service_level": "0.5"}, "min_value"),
        ({"service_level": "1"}, "max_value"),
        ({"service_level": "0.9501"}, "max_decimal_places"),
        ({"service_level": 0.95}, "float_not_allowed"),
        ({"monthly_budget_cap": "0"}, "min_value"),
        ({"monthly_budget_cap": "10.001"}, "max_decimal_places"),
        ({"review_period_days": 0}, "min_value"),
        ({"review_period_days": 366}, "max_value"),
        ({"review_period_days": "7"}, "invalid"),
        ({"proposal_expiry_days": 0}, "min_value"),
        ({"proposal_expiry_days": 91}, "max_value"),
        ({"budget_cap": "1"}, "unknown_field"),
    ],
)
def test_bad_values_are_refused_and_not_audited(
    world: World, tenant_row: PolicySettings, body: dict[str, Any], expected: str
) -> None:
    (field,) = body
    assert code(patch(world, tenant_row, **body), field) == expected
    with tenant_context(world.a.tenant):
        assert not AuditEvent.objects.exists()


def test_the_database_refuses_bad_values_too(world: World, tenant_row: PolicySettings) -> None:
    with tenant_context(world.a.tenant):
        for change in (
            {"service_level": Decimal("0.500")},
            {"service_level": Decimal("1")},
            {"monthly_budget_cap": Decimal("0")},
            {"review_period_days": 0},
            {"review_period_days": 366},
            {"proposal_expiry_days": 0},
            {"proposal_expiry_days": 91},
        ):
            with pytest.raises(IntegrityError), transaction.atomic():
                PolicySettings.objects.filter(pk=tenant_row.pk).update(**change)
        with pytest.raises(IntegrityError), transaction.atomic():
            PolicySettings.objects.create()  # a second row for the tenant


def test_only_the_organisation_sets_when_proposals_expire(
    world: World, food: Category, tenant_row: PolicySettings
) -> None:
    changed = patch(world, tenant_row, proposal_expiry_days=3)
    assert changed.json()["effective"]["proposal_expiry_days"] == {"value": 3, "source": "tenant"}
    refused = call(world, "post", reverse(LIST), {"category": food.pk, "proposal_expiry_days": 5})
    assert code(refused, "proposal_expiry_days") == "organisation_only"
    created = call(world, "post", reverse(LIST), {"category": food.pk}).json()
    assert created["effective"]["proposal_expiry_days"] == {"value": 3, "source": "tenant"}
    with tenant_context(world.a.tenant):
        own = PolicySettings.objects.get(category=food)
        assert code(patch(world, own, proposal_expiry_days=5), "proposal_expiry_days") == (
            "organisation_only"
        )
        assert patch(world, own, proposal_expiry_days=None).status_code == 200
        with pytest.raises(IntegrityError, match="tenant_only"), transaction.atomic():
            PolicySettings.objects.filter(pk=own.pk).update(proposal_expiry_days=5)


def test_one_row_for_each_scope_and_it_keeps_its_scope(
    world: World, food: Category, tenant_row: PolicySettings
) -> None:
    assert call(world, "post", reverse(LIST), {"category": food.pk}).status_code == 201
    for category in (food.pk, None):
        answer = call(world, "post", reverse(LIST), {"category": category})
        assert code(answer, "category") == "unique"
    assert code(call(world, "post", reverse(LIST), {}), "category") == "required"
    assert code(patch(world, tenant_row, category=food.pk), "category") == "immutable"
    same = patch(world, tenant_row, category=None, review_period_days=10)
    assert same.status_code == 200


def test_every_change_is_audited_once(
    world: World, food: Category, tenant_row: PolicySettings
) -> None:
    patch(world, tenant_row, service_level="0.98", review_period_days=14)
    patch(world, tenant_row, service_level="0.980")  # no change, so no event
    call(world, "post", reverse(LIST), {"category": food.pk, "monthly_budget_cap": "100"})
    with tenant_context(world.a.tenant):
        changed, created = AuditEvent.objects.order_by("id")
        assert changed.event_type == "policysettings.updated"
        assert changed.actor_id == world.a.users["admin"].pk
        assert changed.target_id == str(tenant_row.pk)
        assert changed.payload["changes"] == {
            "review_period_days": {"old": None, "new": 14},
            "service_level": {"old": None, "new": "0.980"},
        }
        assert created.event_type == "policysettings.created"
        assert created.payload["after"]["category_id"] == food.pk
        assert created.payload["after"]["monthly_budget_cap"] == "100.00"


def test_the_backfill_gives_each_tenant_one_row(world: World) -> None:
    with tenant_context(world.a.tenant):
        PolicySettings.objects.all().delete()
    migration = import_module("policies.migrations.0002_backfill_tenant_settings")
    old_apps = MigrationLoader(connection).project_state(("policies", "0001_initial")).apps
    migration.backfill(old_apps, None)
    migration.backfill(old_apps, None)
    for tenant in (world.a.tenant, world.b.tenant):
        with tenant_context(tenant):
            assert PolicySettings.objects.filter(category=None).count() == 1


# ---- items in categories -------------------------------------------------------------------------


def test_a_buyer_puts_items_in_categories(world: World, food: Category) -> None:
    assert world.a.item is not None
    url = reverse("catalog:item-detail", kwargs={"pk": world.a.item.pk})
    moved = call(world, "patch", url, {"category": food.pk}, "buyer")
    assert (moved.json()["category"], moved.json()["category_name"]) == (food.pk, "Food")
    listed = reverse("catalog:item-list")
    api = World.client_for(world.a.users["viewer"])
    assert api.get(listed, {"category": food.pk}).json()["count"] == 1
    assert api.get(listed, {"category": food.pk + 1}).json()["count"] == 0
    with tenant_context(world.a.tenant):
        event = AuditEvent.objects.get(event_type="item.updated")
        assert event.payload["changes"] == {"category_id": {"old": None, "new": food.pk}}
    out = call(world, "patch", url, {"category": None}, "buyer")
    assert (out.json()["category"], out.json()["category_name"]) == (None, None)


def test_an_inactive_category_takes_no_new_items(world: World, food: Category) -> None:
    assert world.a.item is not None
    url = reverse("catalog:item-detail", kwargs={"pk": world.a.item.pk})
    assert call(world, "patch", url, {"category": food.pk}).status_code == 200
    off = call(
        world,
        "patch",
        reverse("catalog:category-detail", kwargs={"pk": food.pk}),
        {"is_active": False},
        "buyer",
    )
    assert off.status_code == 200
    # The item that is in it stays editable, also when the form sends the category back.
    kept = call(world, "patch", url, {"name": "Renamed", "category": food.pk})
    assert kept.status_code == 200, kept.content
    new = {"sku": "N-1", "name": "New", "stock_unit": "unit", "category": food.pk}
    refused = call(world, "post", reverse("catalog:item-list"), new)
    assert code(refused, "category") == "category_inactive"
    assert call(world, "patch", url, {"category": None}).status_code == 200
    assert code(call(world, "patch", url, {"category": food.pk}), "category") == "category_inactive"


def test_category_names_are_unique_in_a_tenant(world: World, food: Category) -> None:
    answer = call(world, "post", reverse("catalog:category-list"), {"name": "Food"})
    assert code(answer, "name") == "unique"
    with tenant_context(world.b.tenant):
        Category.objects.create(name="Food")


# ---- forecast runs -------------------------------------------------------------------------------


def test_a_run_uses_the_review_period_of_each_category(
    world: World, food: Category, tenant_row: PolicySettings
) -> None:
    tenant = world.a.tenant
    with tenant_context(tenant):
        Item.objects.update(is_active=False)
    plain, in_food = make_item(tenant, "PLAIN", weeks=40), make_item(tenant, "FOOD", weeks=40)
    with tenant_context(tenant):
        Item.objects.filter(pk=in_food.pk).update(category=food)
        PolicySettings.objects.filter(pk=tenant_row.pk).update(review_period_days=14)
        PolicySettings.objects.create(category=food, review_period_days=28)
    assert start(world).status_code == 202
    with tenant_context(tenant):
        assert ForecastRun.objects.get().review_period_days == 14
        weeks = dict(Forecast.objects.values_list("item_id", "horizon_weeks"))
        # Lead time of 7 days, plus the review period.
        assert weeks == {plain.pk: 3, in_food.pk: 5}
