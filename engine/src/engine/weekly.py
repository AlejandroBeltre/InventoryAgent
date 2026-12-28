"""Weekly demand series with stockout weeks masked, and the planning horizon (FR-B4, FR-C5).

Pure Python, no Django. This is the data preparation step in front of every forecasting model.

Weeks
-----
* A week runs from Monday to Sunday and is named by its Monday, as in `engine.stockouts`.
* Only complete weeks are in the series. The week that contains `as_of` is left out unless `as_of`
  is its Sunday: a half-finished week looks like a fall in demand. Sales left out this way are
  reported as a warning.
* The series starts in the week of the first sale. Earlier weeks cannot be told apart from "not on
  sale yet", so they are not read as zero demand. If the client's data starts in the middle of a
  week, the first week can be too low; nothing in the data shows it.
* The series has no holes: every week from the first to the last one is present.
* It ends with the last complete week, or earlier if the client has not sent the latest sales. Pass
  `client_last_sale`, the date of the last sale of any item of the client: the complete weeks after
  it are missing, not zero, and are left out with a warning. In a week when another item sold, an
  item without sales does have zero demand. A forecast starts in the week after the series, so its
  horizon must cover the missing weeks too (`missing_sales_weeks`).

What each week says
-------------------
* OBSERVED: the stock history covers the whole week and shows no stockout. `demand` is what was
  sold, and zero sales are a real zero.
* STOCKOUT: at least one day of the week was a stockout. `demand` is None (missing), never zero and
  never the partial sales, because customers may have wanted more. `sold` still has the sales.
* UNVERIFIED: no stockout is known, but the stock history does not cover the whole week (before the
  first count, or in a gap between counts). `demand` is what was sold, and a zero may hide a
  stockout. This is why a SKU without stock history stays at Tier 1 (SOW, Calibration tiers).

Status (rule 3: loud failure)
-----------------------------
* OK: the series can be used. Check `stock_status` too: INSUFFICIENT_DATA there means no stock
  counts, so every week that is not a recorded stockout is UNVERIFIED.
* INSUFFICIENT_DATA: no sale in any complete week. There are no weeks.
* INCONSISTENT: the stock history contradicts itself (see `engine.stockouts`), so stockouts could
  not be derived. The weeks are returned for display, but the caller must check the status.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum

from engine.stockouts import (
    DEFAULT_MAX_GAP_DAYS,
    Issue,
    IssueCode,
    Quantity,
    SeriesKey,
    SkuStockHistory,
    SkuStockoutResult,
    Status,
    derive_sku_stockouts,
    require_exact,
)

_WEEK = timedelta(days=7)


class WeekState(StrEnum):
    OBSERVED = "observed"
    STOCKOUT = "stockout"
    UNVERIFIED = "unverified"


@dataclass(frozen=True)
class SaleEntry:
    date: date
    quantity: Quantity

    def __post_init__(self) -> None:
        require_exact("quantity", self.quantity)
        if self.quantity <= 0:
            raise ValueError(f"sale quantity must be above zero (got {self.quantity})")


@dataclass(frozen=True)
class SkuHistory:
    """Everything the preparation step reads for one item at one location."""

    stock: SkuStockHistory  # carries the series key
    sales: Sequence[SaleEntry] = ()

    @property
    def key(self) -> SeriesKey:
        return self.stock.key


@dataclass(frozen=True)
class WeekBucket:
    week_start: date  # a Monday
    sold: Decimal
    state: WeekState

    @property
    def demand(self) -> Decimal | None:
        """The value for a model: None (missing) in a stockout week."""
        return None if self.state is WeekState.STOCKOUT else self.sold


@dataclass(frozen=True)
class WeeklySeries:
    key: SeriesKey
    status: Status
    stock_status: Status  # of the stockout derivation
    as_of: date  # the data cutoff
    weeks: tuple[WeekBucket, ...] = ()
    errors: tuple[Issue, ...] = ()  # why a status is not OK
    warnings: tuple[Issue, ...] = ()  # informational, statuses unaffected

    @property
    def demand(self) -> tuple[Decimal | None, ...]:
        return tuple(week.demand for week in self.weeks)


@dataclass(frozen=True)
class PlanningHorizon:
    """Lead time plus review period: how far ahead one order decision has to look."""

    lead_time_days: int
    review_period_days: int

    def __post_init__(self) -> None:
        for name, value, lowest in (
            ("lead_time_days", self.lead_time_days, 0),
            ("review_period_days", self.review_period_days, 1),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < lowest:
                raise ValueError(f"{name} must be a whole number of at least {lowest}")

    @property
    def days(self) -> int:
        return self.lead_time_days + self.review_period_days

    @property
    def weeks(self) -> int:
        """Whole weeks that cover the horizon: a started week counts, so none is cut short."""
        return -(-self.days // 7)


def week_start(day: date) -> date:
    """The Monday of the week of a day."""
    return day - timedelta(days=day.weekday())


def first_open_week(as_of: date) -> date:
    """The Monday after the last week that is complete on this day."""
    return week_start(as_of + timedelta(days=1))


def missing_sales_weeks(client_last_sale: date, *, as_of: date) -> tuple[date, ...]:
    """The Mondays of the complete weeks after the last sale of any item, oldest first.

    Usually empty. A week without any sale before that last sale is not missing: the client sent
    sales after it, so it was a week without sales.
    """
    monday, end = week_start(client_last_sale) + _WEEK, first_open_week(as_of)
    return tuple(monday + i * _WEEK for i in range(max(0, (end - monday).days // 7)))


def _weeks_touched(spans: Sequence[tuple[date, date]], first: date, end: date) -> set[date]:
    """Mondays in [first, end) of the weeks that share a day with a span."""
    touched: set[date] = set()
    for start, stop in spans:
        monday = max(week_start(start), first)
        while monday <= stop and monday < end:
            touched.add(monday)
            monday += _WEEK
    return touched


def _sales_during_stockout(sales: Sequence[SaleEntry], stockouts: SkuStockoutResult) -> list[Issue]:
    """Sales after the first day of a stockout: that stock came back earlier than recorded.

    The first day itself is normal, because the last units are sold on it.
    """
    days = {s.date for s in sales}
    odd = sorted(day for day in days if any(p.start < day <= p.end for p in stockouts.periods))
    if not odd:
        return []
    message = f"sales on {len(odd)} day(s) that the stock history shows as out of stock"
    return [Issue(IssueCode.SALES_DURING_STOCKOUT, message, odd[0])]


def build_weekly_series(
    history: SkuHistory,
    *,
    as_of: date,
    client_last_sale: date | None = None,
    max_gap_days: int = DEFAULT_MAX_GAP_DAYS,
) -> WeeklySeries:
    """The weekly series of one item at one location. See the module docstring for the rules.

    Without `client_last_sale` no week counts as missing, so every week without sales is a zero.
    """
    stockouts = derive_sku_stockouts(history.stock, as_of=as_of, max_gap_days=max_gap_days)
    errors = list(stockouts.errors)
    warnings = list(stockouts.warnings)

    open_week = first_open_week(as_of)
    missing = missing_sales_weeks(client_last_sale, as_of=as_of) if client_last_sale else ()
    end = missing[0] if missing else open_week  # the Monday after the last week of the series
    sales = [s for s in history.sales if s.date < end]
    after = sum(s.date > as_of for s in history.sales)
    late = sum(end <= s.date < open_week for s in history.sales)
    incomplete = len(history.sales) - len(sales) - late - after
    if after:
        message = f"{after} sale(s) dated after {as_of.isoformat()} were ignored"
        warnings.append(Issue(IssueCode.RECORDS_AFTER_AS_OF_IGNORED, message, as_of))
    if incomplete:
        message = (
            f"{incomplete} sale(s) in the incomplete week of {open_week.isoformat()} were left out"
        )
        warnings.append(Issue(IssueCode.INCOMPLETE_WEEK_EXCLUDED, message, open_week))
    if missing:
        message = f"no item has sales in the last {len(missing)} complete week(s)"
        if late:  # they arrived after the caller asked for the last sale
            message += f"; {late} later sale(s) of this item were left out"
        warnings.append(Issue(IssueCode.SALES_WEEKS_MISSING, message, end))
    if not sales:
        errors.append(Issue(IssueCode.NO_SALES, "no sales in any complete week"))
        return WeeklySeries(
            history.key,
            Status.INSUFFICIENT_DATA,
            stockouts.status,
            as_of,
            errors=tuple(errors),
            warnings=tuple(warnings),
        )
    warnings += _sales_during_stockout(sales, stockouts)

    sold: dict[date, Decimal] = {}
    for sale in sales:
        monday = week_start(sale.date)
        sold[monday] = sold.get(monday, Decimal(0)) + sale.quantity

    first = min(sold)
    out = _weeks_touched([(p.start, p.end) for p in stockouts.periods], first, end)
    unknown = _weeks_touched([(u.start, u.end) for u in stockouts.unknown], first, end)
    covered_from = min(
        (c.as_of_date for c in history.stock.counts if stockouts.status is Status.OK), default=None
    )

    weeks: list[WeekBucket] = []
    monday = first
    while monday < end:
        if monday in out:
            state = WeekState.STOCKOUT
        elif covered_from is None or monday < covered_from or monday in unknown:
            state = WeekState.UNVERIFIED
        else:
            state = WeekState.OBSERVED
        weeks.append(WeekBucket(monday, sold.get(monday, Decimal(0)), state))
        monday += _WEEK

    inconsistent = stockouts.status is Status.INCONSISTENT
    return WeeklySeries(
        history.key,
        Status.INCONSISTENT if inconsistent else Status.OK,
        stockouts.status,
        as_of,
        tuple(weeks),
        tuple(errors),
        tuple(warnings),
    )


def build_weekly_series_set(
    histories: Sequence[SkuHistory], *, as_of: date, max_gap_days: int = DEFAULT_MAX_GAP_DAYS
) -> tuple[WeeklySeries, ...]:
    """The series of many items and locations, sorted by key. Series stay separate.

    Raises ValueError if two histories share a key (a caller bug; never merged silently).
    """
    keys = [h.key for h in histories]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate series key in histories")
    return tuple(
        build_weekly_series(h, as_of=as_of, max_gap_days=max_gap_days)
        for h in sorted(histories, key=lambda h: h.key)
    )
