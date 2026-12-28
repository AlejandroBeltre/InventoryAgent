"""The risk checks (FR-E1, FR-E2): one table of cases for each, at and around every limit."""

from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

from engine.risk import (
    DEFAULT_THRESHOLDS,
    Budget,
    EarlierOrder,
    Finding,
    RiskKind,
    RiskReason,
    RiskSeverity,
    RiskStatus,
    RiskThresholds,
    check_budget,
    check_duplicate,
    check_new_supplier,
    check_quantity_against_forecast,
    check_split_order,
    check_unit_price,
    failed,
)

D = Decimal
TODAY = date(2026, 1, 5)
MEDIUM, HIGH = RiskSeverity.MEDIUM, RiskSeverity.HIGH


def outcome(finding: Finding) -> tuple[str, RiskSeverity | None]:
    return finding.reason.value, finding.severity


@pytest.mark.parametrize(
    ("cost", "past", "expected"),
    [
        ("10", "10 10 10", ("PRICE_IN_RANGE", None)),
        ("11", "10 10 10", ("PRICE_IN_RANGE", None)),
        ("11.0001", "10 10 10", ("PRICE_ABOVE_HISTORY", MEDIUM)),
        ("12.5", "10 10 10", ("PRICE_ABOVE_HISTORY", MEDIUM)),
        ("12.5001", "10 10 10", ("PRICE_ABOVE_HISTORY", HIGH)),
        ("7", "10 10 10", ("PRICE_IN_RANGE", None)),
        ("6.9999", "10 10 10", ("PRICE_BELOW_HISTORY", MEDIUM)),
        ("0", "10 10 10", ("PRICE_BELOW_HISTORY", MEDIUM)),
        # The median: one odd purchase moves nothing, and an even number takes the middle.
        ("14", "10 10 100", ("PRICE_ABOVE_HISTORY", HIGH)),
        ("11", "8 10 12 14", ("PRICE_IN_RANGE", None)),
        # Few purchases do not prove a price normal, but they can show that it is not.
        ("10", "", ("PRICE_HISTORY_SHORT", MEDIUM)),
        ("10", "10 10", ("PRICE_HISTORY_SHORT", MEDIUM)),
        ("20", "10", ("PRICE_ABOVE_HISTORY", HIGH)),
        ("1", "10", ("PRICE_BELOW_HISTORY", MEDIUM)),
    ],
)
def test_unit_price(cost: str, past: str, expected: Any) -> None:
    assert outcome(check_unit_price(D(cost), [D(p) for p in past.split()])) == expected


def test_unit_price_numbers() -> None:
    finding = check_unit_price(D("12"), [D("9"), D("10"), D("9.0001")])
    assert finding.numbers == {
        "unit_cost": D("12"),
        "purchases": 3,
        "history_days": 365,
        "min_purchases": 3,
        "above_medium_percent": D(10),
        "above_high_percent": D(25),
        "below_medium_percent": D(30),
        "typical_cost": D("9.0001"),
        "change_percent": D("33.3"),
    }


@pytest.mark.parametrize(
    ("quantity", "position", "needed", "expected"),
    [
        ("20", "0", "20", ("QUANTITY_IN_RANGE", None)),
        ("30", "0", "20", ("QUANTITY_IN_RANGE", None)),
        ("30.001", "0", "20", ("QUANTITY_ABOVE_FORECAST", MEDIUM)),
        ("60", "0", "20", ("QUANTITY_ABOVE_FORECAST", MEDIUM)),
        ("60.001", "0", "20", ("QUANTITY_ABOVE_FORECAST", HIGH)),
        # What is there already counts.
        ("20", "50", "20", ("QUANTITY_ABOVE_FORECAST", HIGH)),
        ("5", "15", "20", ("QUANTITY_IN_RANGE", None)),
        ("4.999", "15", "20", ("QUANTITY_BELOW_FORECAST", MEDIUM)),
        ("20", "0", None, ("NO_FORECAST", MEDIUM)),
    ],
)
def test_quantity(quantity: str, position: str, needed: str | None, expected: Any) -> None:
    finding = check_quantity_against_forecast(
        D(quantity), D(position), None if needed is None else D(needed)
    )
    assert outcome(finding) == expected
    assert finding.numbers["stock_after"] == D(quantity) + D(position)
    assert (finding.numbers["times_needed"] is None) == (needed is None)


@pytest.mark.parametrize(
    ("purchases", "any_purchases", "expected"),
    [
        (0, True, ("SUPPLIER_NEW", HIGH)),
        (1, True, ("SUPPLIER_KNOWN", None)),
        (0, False, ("NO_PURCHASE_HISTORY", MEDIUM)),
    ],
)
def test_new_supplier(purchases: int, any_purchases: bool, expected: Any) -> None:
    first = TODAY if purchases else None
    finding = check_new_supplier(purchases, first, any_purchases)
    assert outcome(finding) == expected
    assert finding.numbers == {"purchases": purchases, "first_purchase": first}


def order(days_ago: int, quantity: str, same: bool = True, pending: bool = False) -> EarlierOrder:
    return EarlierOrder(TODAY - timedelta(days=days_ago), D(quantity), same, pending)


@pytest.mark.parametrize(
    ("earlier", "expected", "other"),
    [
        ([], ("NO_DUPLICATE", None), None),
        ([order(0, "100")], ("SAME_ORDER_AGAIN", HIGH), "100"),
        ([order(6, "100")], ("SAME_ORDER_AGAIN", HIGH), "100"),
        ([order(7, "100")], ("NO_DUPLICATE", None), None),
        ([order(60, "100", pending=True)], ("SAME_ORDER_AGAIN", HIGH), "100"),
        # Another order never hides a duplicate, although its quantity is nearer.
        ([order(1, "89.5"), order(1, "111")], ("SAME_ORDER_AGAIN", HIGH), "111"),
        ([order(1, "111"), order(1, "89.5")], ("SAME_ORDER_AGAIN", HIGH), "111"),
        # A date in the future, from a typing error, hides nothing.
        ([order(-3, "100")], ("SAME_ORDER_AGAIN", HIGH), "100"),
        # Within 10% of the larger of the two.
        ([order(1, "90")], ("SAME_ORDER_AGAIN", HIGH), "90"),
        ([order(1, "89.999")], ("ITEM_ORDERED_RECENTLY", MEDIUM), "89.999"),
        ([order(1, "111.111")], ("SAME_ORDER_AGAIN", HIGH), "111.111"),
        ([order(1, "111.112")], ("ITEM_ORDERED_RECENTLY", MEDIUM), "111.112"),
        ([order(1, "100", same=False)], ("ITEM_ORDERED_RECENTLY", MEDIUM), "100"),
        # The most similar one decides, wherever it is in the list.
        (
            [order(1, "5"), order(1, "100", same=False), order(2, "95"), order(9, "100")],
            ("SAME_ORDER_AGAIN", HIGH),
            "95",
        ),
    ],
)
def test_duplicate(earlier: list[EarlierOrder], expected: Any, other: str | None) -> None:
    finding = check_duplicate(D(100), earlier, TODAY)
    assert outcome(finding) == expected
    assert finding.numbers["other_quantity"] == (None if other is None else D(other))


def test_the_order_of_two_equally_similar_orders_does_not_matter() -> None:
    first, second = order(1, "95"), order(1, "105")
    findings = [check_duplicate(D(100), rows, TODAY) for rows in ([first, second], [second, first])]
    assert findings[0] == findings[1]
    assert findings[0].numbers["other_quantity"] == D(95)


def test_other_limits_are_used_and_recorded() -> None:
    limits = RiskThresholds(price_above_medium=D(50), price_above_high=D(60), duplicate_days=30)
    price = check_unit_price(D(14), [D(10)] * 3, limits)
    assert outcome(price) == ("PRICE_IN_RANGE", None)
    assert price.numbers["above_medium_percent"] == D(50)
    duplicate = check_duplicate(D(1), [order(20, "1")], TODAY, limits)
    assert (duplicate.reason, duplicate.numbers["days"]) == (RiskReason.SAME_ORDER_AGAIN, 30)


@pytest.mark.parametrize(
    "limits",
    [
        {"price_history_days": 0},
        {"price_min_purchases": 0},
        {"split_days": 0},
        {"split_amount": D(0)},
        {"duplicate_days": 0},
        {"price_above_medium": D(30)},
        {"price_above_medium": D(-1)},
        {"price_below_medium": D(101)},
        {"quantity_medium": D("0.9")},
        {"quantity_medium": D(4)},
        {"duplicate_tolerance": D(-1)},
    ],
)
def test_limits_that_make_no_sense_are_refused(limits: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        RiskThresholds(**limits)


def test_facts_that_make_no_sense_are_refused() -> None:
    with pytest.raises(ValueError):
        check_unit_price(D("NaN"), [])
    with pytest.raises(ValueError):
        check_unit_price(D(1), [D(0)])
    with pytest.raises(ValueError):
        check_quantity_against_forecast(D(1), D(-1), D(1))
    with pytest.raises(ValueError):
        check_quantity_against_forecast(D(1), D(0), D(0))
    with pytest.raises(ValueError):
        check_new_supplier(0, TODAY, True)
    with pytest.raises(ValueError):
        check_new_supplier(1, TODAY, False)
    with pytest.raises(ValueError):
        check_duplicate(D(0), [], TODAY)


def test_only_a_passed_check_has_no_severity() -> None:
    crashed = failed(RiskKind.DUPLICATE)
    assert (crashed.status, crashed.severity) == (RiskStatus.FAILED, HIGH)
    with pytest.raises(ValueError):
        Finding(RiskKind.UNIT_PRICE, RiskReason.PRICE_HISTORY_SHORT, None, {})
    with pytest.raises(ValueError):
        Finding(RiskKind.UNIT_PRICE, RiskReason.PRICE_IN_RANGE, MEDIUM, {})
    assert DEFAULT_THRESHOLDS == RiskThresholds()


@pytest.mark.parametrize(
    ("order", "others", "expected"),
    [
        ("5000", "", ("NO_OTHER_ORDERS", None)),
        ("50000", "", ("NO_OTHER_ORDERS", None)),  # one large order is not a split one
        ("5000", "5000", ("ORDERS_WITHIN_LIMIT", None)),
        ("5000", "5000.01", ("ORDERS_ABOVE_LIMIT", HIGH)),
        ("4000", "4000 4000", ("ORDERS_ABOVE_LIMIT", HIGH)),
        # A large one among them does not hide the others.
        ("50000", "1", ("ORDERS_ABOVE_LIMIT", HIGH)),
        ("1", "50000", ("ORDERS_ABOVE_LIMIT", HIGH)),
        ("5000", "0", ("ORDERS_WITHIN_LIMIT", None)),
    ],
)
def test_split_order(order: str, others: str, expected: Any) -> None:
    limits = RiskThresholds(split_amount=D(10_000))
    totals = [D(total) for total in others.split()]
    finding = check_split_order(D(order), totals, limits)
    assert outcome(finding) == expected
    assert finding.numbers == {
        "days": 7,
        "limit": D(10_000),
        "order_total": D(order),
        "other_orders": len(totals),
        "total": D(order) + sum(totals),
    }


def test_split_order_without_a_limit_is_only_known_for_a_single_order() -> None:
    assert outcome(check_split_order(D(1), [])) == ("NO_OTHER_ORDERS", None)
    finding = check_split_order(D(1), [D(1)])
    assert outcome(finding) == ("ORDER_LIMIT_UNKNOWN", MEDIUM)
    assert finding.status is RiskStatus.INSUFFICIENT_DATA


@pytest.mark.parametrize(
    ("budgets", "expected"),
    [
        ([], ("NO_BUDGET_CAP", None)),
        ([("100", "60", "30", "10")], ("WITHIN_BUDGET", None)),
        ([("100", "60", "30", "10.01")], ("BUDGET_EXCEEDED", HIGH)),
        ([("100", "100.01", "0", "0")], ("BUDGET_EXCEEDED", HIGH)),
        ([("100", "0", "100.01", "0")], ("BUDGET_EXCEEDED", HIGH)),
        # Any of them is enough, wherever it is.
        ([("100", "1", "0", "0"), ("5", "6", "0", "0")], ("BUDGET_EXCEEDED", HIGH)),
        ([("5", "6", "0", "0"), ("100", "1", "0", "0")], ("BUDGET_EXCEEDED", HIGH)),
    ],
)
def test_budget(budgets: list[tuple[str, str, str, str]], expected: Any) -> None:
    finding = check_budget(
        date(2026, 1, 1), [Budget(D(a), D(b), D(c), D(d)) for a, b, c, d in budgets]
    )
    assert outcome(finding) == expected


def test_budget_numbers() -> None:
    finding = check_budget(date(2026, 1, 1), [Budget(D(9), D(4), D(3), D(1), "Food")])
    assert finding.numbers == {
        "month": date(2026, 1, 1),
        "budgets": [
            {
                "category": "Food",
                "cap": D(9),
                "order": D(4),
                "committed": D(3),
                "waiting": D(1),
                "total": D(8),
            }
        ],
    }


@pytest.mark.parametrize("bad", [D(-1), D("NaN"), 1.5])
def test_split_order_and_budget_refuse_a_bad_amount(bad: Any) -> None:
    calls: list[Callable[[], Finding]] = [
        lambda: check_split_order(bad, []),
        lambda: check_split_order(D(1), [bad]),
        lambda: check_budget(TODAY, [Budget(bad, D(1), D(0), D(0))]),
        lambda: check_budget(TODAY, [Budget(D(1), D(1), bad, D(0))]),
    ]
    for call in calls:
        with pytest.raises(ValueError, match="must"):
            call()
