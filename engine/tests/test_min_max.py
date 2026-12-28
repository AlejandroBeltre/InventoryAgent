"""The manual min/max rule (FR-C5, FR-D1): properties for any input, and cases worked by hand."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from engine.min_max import (
    FORMULA_VERSION,
    MANUAL_RULE,
    MinMaxInputs,
    MinMaxNumbers,
    MinMaxReason,
    MinMaxRule,
    plan_min_max,
)
from engine.policy import PolicyStatus
from engine.tiers import Tier

D = Decimal
TODAY = date(2026, 1, 5)
RULE = MinMaxRule(D("10"), D("40"))


def _inputs(
    on_hand: str | None = "0",
    *,
    on_order: str = "0",
    moq: str = "1",
    pack: str = "1",
    age: int = 0,
) -> MinMaxInputs:
    return MinMaxInputs(
        moq=D(moq),
        pack_size=D(pack),
        on_hand=None if on_hand is None else D(on_hand),
        stock_date=None if on_hand is None else TODAY - timedelta(days=age),
        on_order=D(on_order),
        as_of=TODAY,
    )


@pytest.mark.parametrize(
    ("inputs", "expected"),
    [
        # position, shortage, packs, quantity, above the maximum
        (_inputs("4"), (4, 36, 36, 36, 0)),
        (_inputs("9.999"), ("9.999", "30.001", 31, 31, "0.999")),
        (_inputs("10"), (10, 0, 0, 0, 0)),  # at the minimum is not below it
        (_inputs("60"), (60, 0, 0, 0, 0)),  # more than the maximum is no order, not a return
        (_inputs("4", on_order="5"), (9, 31, 31, 31, 0)),
        (_inputs("4", on_order="6"), (10, 0, 0, 0, 0)),
        (_inputs("4", pack="24"), (4, 36, 2, 48, 12)),
        (_inputs("4", pack="24", moq="50"), (4, 36, 3, 72, 36)),
        (_inputs("1.5", pack="2.5"), ("1.5", "38.5", 16, 40, "1.5")),
    ],
)
def test_worked_cases(inputs: MinMaxInputs, expected: tuple[str | int, ...]) -> None:
    position, shortage, packs, quantity, above = expected
    plan = plan_min_max(Tier.MANUAL, RULE, inputs)
    assert plan.numbers == MinMaxNumbers(
        D(position), D(shortage), int(packs), D(quantity), D(above)
    )
    ordered = plan.numbers.packs > 0
    assert plan.reason is (MinMaxReason.BELOW_MINIMUM if ordered else MinMaxReason.ENOUGH_STOCK)
    assert plan.status is (PolicyStatus.ORDER if ordered else PolicyStatus.NO_ORDER)


def test_every_plan_says_that_it_is_a_manual_rule() -> None:
    for rule in (RULE, None):
        plan = plan_min_max(Tier.MANUAL, rule, _inputs())
        assert (plan.basis, plan.formula_version) == (MANUAL_RULE, FORMULA_VERSION)
        assert plan.rule is rule


@pytest.mark.parametrize(
    ("rule", "inputs", "reason"),
    [
        (None, _inputs("4"), MinMaxReason.NO_RULE),
        (None, _inputs(None), MinMaxReason.NO_RULE),
        (RULE, _inputs(None), MinMaxReason.STOCK_UNKNOWN),
        (RULE, _inputs("4", age=36), MinMaxReason.STOCK_OUTDATED),
    ],
)
def test_without_a_rule_or_a_usable_stock_there_are_no_numbers(
    rule: MinMaxRule | None, inputs: MinMaxInputs, reason: MinMaxReason
) -> None:
    plan = plan_min_max(Tier.MANUAL, rule, inputs)
    assert (plan.reason, plan.status, plan.numbers) == (
        reason,
        PolicyStatus.INSUFFICIENT_DATA,
        None,
    )


def test_stock_counts_until_the_age_at_which_data_is_stale() -> None:
    assert plan_min_max(Tier.MANUAL, RULE, _inputs("4", age=35)).status is PolicyStatus.ORDER


@pytest.mark.parametrize("tier", [t for t in Tier if t is not Tier.MANUAL])
def test_an_item_with_a_forecast_gets_no_manual_plan(tier: Tier) -> None:
    with pytest.raises(ValueError, match="only for tier 0"):
        plan_min_max(tier, RULE, _inputs())


@pytest.mark.parametrize(
    ("minimum", "maximum"),
    [("0", "5"), ("-1", "5"), ("5", "4.999"), ("1.0001", "5"), ("1", "NaN"), ("1", "Infinity")],
)
def test_a_rule_that_cannot_be_right_is_refused(minimum: str, maximum: str) -> None:
    with pytest.raises(ValueError, match="m(in|ax)imum must"):
        MinMaxRule(D(minimum), D(maximum))


def test_inputs_that_cannot_be_right_are_refused() -> None:
    for bad in ({"on_hand": "-1"}, {"on_order": "-1"}, {"moq": "0"}, {"pack": "0"}):
        with pytest.raises(ValueError, match="must"):
            _inputs(**bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="together"):
        MinMaxInputs(D(1), D(1), D(5), None, D(0), TODAY)


quantity = st.decimals(min_value=0, max_value=10**6, places=3)
above_zero = st.decimals(min_value=D("0.001"), max_value=10**6, places=3)


@given(
    limits=st.tuples(above_zero, above_zero).map(sorted),
    on_hand=quantity,
    on_order=quantity,
    moq=above_zero,
    pack=above_zero,
)
def test_an_order_reaches_the_maximum_with_no_pack_too_many(
    limits: list[Decimal], on_hand: Decimal, on_order: Decimal, moq: Decimal, pack: Decimal
) -> None:
    rule = MinMaxRule(*limits)
    inputs = MinMaxInputs(moq, pack, on_hand, TODAY, on_order, TODAY)
    numbers = plan_min_max(Tier.MANUAL, rule, inputs).numbers
    assert numbers is not None
    assert numbers.quantity == numbers.packs * pack
    if on_hand + on_order >= rule.minimum:
        assert numbers.quantity == 0
        return
    after = numbers.position + numbers.quantity
    assert numbers.quantity >= moq and after >= rule.maximum
    assert numbers.above_maximum == after - rule.maximum
    assert after - pack < rule.maximum or numbers.quantity - pack < moq
