"""Stockout derivation from stock history (FR-B4).

Pure Python, no Django. Inputs are plain frozen dataclasses so a later adapter can map
ORM rows onto them; this module never sees a model.

Model of the data
-----------------
* A ``StockCount`` is an absolute on-hand observation at END of its date. It resets the
  level to its value. Same-day adjustments are considered already included in it.
* A ``StockAdjustmentEntry`` is a signed change. Between two counts the level is carried
  forward from the earlier count and changed by every adjustment dated after that count
  and before the next one. The level on a day includes that day's adjustments.
  Adjustments dated before the first count are not applied (the level before the first
  count is unknown) and are reported as a warning. Sales and receipts are NOT inputs, so
  the carried level only moves with adjustments; the next count is the real correction.
* A ``RecordedPeriod`` is an explicit stockout range (start, nullable end = still out).

What "recorded overrides derived" means
---------------------------------------
The data model can only say "out of stock"; nothing can say "in stock despite zero".
Therefore recorded information ADDS to derived information and never removes it:

* ``StockCount.is_stockout=True`` marks that single date as a recorded stockout day even
  when ``on_hand > 0``.
* A recorded period marks all its days (end inclusive; end None = out up to ``as_of``).
* The result is the union of derived and recorded days. Where a recorded period overlaps
  or touches a derived one, they merge into one period whose ``source`` is RECORDED (the
  recorded value takes precedence for provenance). Bounds are the union.

Status model (rule 3: loud failure)
-----------------------------------
Every SKU result carries one explicit status:

* OK: derivation ran. ``periods`` are stockout periods, ``unknown`` are periods the
  history cannot answer (neither stockout nor in stock).
* INSUFFICIENT_DATA: no stock counts on or before ``as_of`` (or no records at all).
  Nothing is derived. Recorded periods and flagged days are still returned in
  ``periods`` because they are explicit facts, but the caller must check the status.
* INCONSISTENT: the history contradicts itself (negative carried level, or two counts
  on one date with different on-hand values). Nothing is derived and nothing is
  corrected; ``errors`` lists the reasons. Recorded periods are still returned.

Quantities are exact: ``Decimal`` or ``int``. A float is refused, because binary rounding
would leave a level such as 0.3 - 0.1 - 0.2 just off zero and hide a stockout.

Rejected at construction (ValueError, never silently fixed): a quantity that is a float, a
boolean, NaN or infinite, negative ``on_hand``, a recorded period whose end is before its
start, a zero adjustment delta.

Other rules
-----------
* Duplicate dates: counts with equal on_hand merge (flags are OR-ed); counts with
  different on_hand are INCONSISTENT. Adjustments on one date are summed.
* Records dated after ``as_of`` are ignored and reported as a warning. Recorded periods
  starting after ``as_of`` are ignored; ending after it (or open) are clipped to
  ``as_of`` and flagged ``open_ended``.
* Without an explicit ``as_of`` the latest date in that SKU's own inputs is used.
* Gap rule: if two consecutive counts (or the last count and ``as_of``) are more than
  ``max_gap_days`` apart, only the first count's own date is known; the days strictly
  between are an unknown period (minus any days recorded as stockout).
* Days before the first count are outside coverage and are not reported as unknown.
* Granularity WEEKLY snaps every stockout and unknown period outward to whole
  Monday-Sunday weeks, so a week touched by a stockout is entirely a stockout week; a
  week touched by unknown but not by a stockout is unknown. DAILY keeps exact days.
* Output is sorted by (item, location) and periods by start; same input, same output.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum

_ONE_DAY = timedelta(days=1)
DEFAULT_MAX_GAP_DAYS = 35

Quantity = Decimal | int


def require_exact(name: str, value: object) -> None:
    """Refuse a quantity that is not an exact, finite number."""
    if isinstance(value, bool) or not isinstance(value, Decimal | int):
        raise ValueError(f"{name} must be a Decimal or an int (got {type(value).__name__})")
    if isinstance(value, Decimal) and not value.is_finite():
        raise ValueError(f"{name} must be a finite number (got {value})")


class Granularity(StrEnum):
    DAILY = "daily"
    WEEKLY = "weekly"


class Status(StrEnum):
    OK = "OK"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
    INCONSISTENT = "INCONSISTENT"


class PeriodSource(StrEnum):
    DERIVED = "derived"
    RECORDED = "recorded"


class IssueCode(StrEnum):
    NO_STOCK_COUNTS = "NO_STOCK_COUNTS"
    NEGATIVE_LEVEL = "NEGATIVE_LEVEL"
    CONFLICTING_COUNTS = "CONFLICTING_COUNTS"
    RECORDS_AFTER_AS_OF_IGNORED = "RECORDS_AFTER_AS_OF_IGNORED"
    ADJUSTMENT_BEFORE_FIRST_COUNT = "ADJUSTMENT_BEFORE_FIRST_COUNT"
    # Weekly series (engine.weekly)
    NO_SALES = "NO_SALES"
    INCOMPLETE_WEEK_EXCLUDED = "INCOMPLETE_WEEK_EXCLUDED"
    SALES_WEEKS_MISSING = "SALES_WEEKS_MISSING"
    SALES_DURING_STOCKOUT = "SALES_DURING_STOCKOUT"


@dataclass(frozen=True, order=True)
class SeriesKey:
    """One stock series: an item at a location. Opaque string ids."""

    item: str
    location: str


@dataclass(frozen=True)
class StockCount:
    as_of_date: date
    on_hand: Quantity
    is_stockout: bool = False

    def __post_init__(self) -> None:
        require_exact("on_hand", self.on_hand)
        if self.on_hand < 0:
            raise ValueError(f"on_hand must not be negative (got {self.on_hand})")


@dataclass(frozen=True)
class StockAdjustmentEntry:
    date: date
    delta: Quantity

    def __post_init__(self) -> None:
        require_exact("delta", self.delta)
        if self.delta == 0:
            raise ValueError("adjustment delta must not be zero")


@dataclass(frozen=True)
class RecordedPeriod:
    start: date
    end: date | None = None  # inclusive; None = still out of stock

    def __post_init__(self) -> None:
        if self.end is not None and self.end < self.start:
            raise ValueError(f"recorded period ends ({self.end}) before it starts ({self.start})")


@dataclass(frozen=True)
class SkuStockHistory:
    key: SeriesKey
    counts: Sequence[StockCount] = ()
    adjustments: Sequence[StockAdjustmentEntry] = ()
    recorded_periods: Sequence[RecordedPeriod] = ()


@dataclass(frozen=True)
class StockoutSpan:
    start: date
    end: date  # inclusive
    open_ended: bool  # still out of stock at the as-of date
    source: PeriodSource


@dataclass(frozen=True)
class UnknownSpan:
    start: date
    end: date  # inclusive


@dataclass(frozen=True)
class Issue:
    code: IssueCode
    message: str
    on: date | None = None


@dataclass(frozen=True)
class SkuStockoutResult:
    key: SeriesKey
    status: Status
    as_of: date | None
    periods: tuple[StockoutSpan, ...] = ()
    unknown: tuple[UnknownSpan, ...] = ()
    errors: tuple[Issue, ...] = field(default=())  # why status is not OK
    warnings: tuple[Issue, ...] = field(default=())  # informational, status unaffected


# --- interval helpers (inclusive date ranges) -------------------------------------------


@dataclass(frozen=True)
class _Comp:
    start: date
    end: date
    open_ended: bool
    recorded: bool


def _merge(comps: Iterable[_Comp]) -> list[_Comp]:
    out: list[_Comp] = []
    for c in sorted(comps, key=lambda x: (x.start, x.end)):
        if out and c.start <= out[-1].end + _ONE_DAY:
            p = out[-1]
            out[-1] = _Comp(
                p.start,
                max(p.end, c.end),
                p.open_ended or c.open_ended,
                p.recorded or c.recorded,
            )
        else:
            out.append(c)
    return out


def _subtract(spans: list[_Comp], cut: list[_Comp]) -> list[_Comp]:
    """Remove the days of ``cut`` (merged, sorted) from ``spans`` (merged, sorted)."""
    out: list[_Comp] = []
    for s in spans:
        cur = s.start
        for c in cut:
            if c.end < cur or c.start > s.end:
                continue
            if c.start > cur:
                out.append(_Comp(cur, c.start - _ONE_DAY, False, False))
            cur = max(cur, c.end + _ONE_DAY)
            if cur > s.end:
                break
        if cur <= s.end:
            out.append(_Comp(cur, s.end, False, False))
    return out


def _snap_week(c: _Comp) -> _Comp:
    return _Comp(
        c.start - timedelta(days=c.start.weekday()),
        c.end + timedelta(days=6 - c.end.weekday()),
        c.open_ended,
        c.recorded,
    )


# --- derivation -------------------------------------------------------------------------


def derive_sku_stockouts(
    history: SkuStockHistory,
    *,
    as_of: date | None = None,
    granularity: Granularity = Granularity.DAILY,
    max_gap_days: int = DEFAULT_MAX_GAP_DAYS,
) -> SkuStockoutResult:
    """Derive the stockout periods of one series. See the module docstring for the rules."""
    if max_gap_days < 1:
        raise ValueError("max_gap_days must be at least 1")
    key = history.key

    all_dates = [c.as_of_date for c in history.counts]
    all_dates += [a.date for a in history.adjustments]
    for rp in history.recorded_periods:
        all_dates.append(rp.start)
        if rp.end is not None:
            all_dates.append(rp.end)
    if as_of is None:
        if not all_dates:
            return SkuStockoutResult(
                key,
                Status.INSUFFICIENT_DATA,
                None,
                errors=(Issue(IssueCode.NO_STOCK_COUNTS, "no stock history at all"),),
            )
        as_of = max(all_dates)

    warnings: list[Issue] = []
    errors: list[Issue] = []

    counts = [c for c in history.counts if c.as_of_date <= as_of]
    adjustments = [a for a in history.adjustments if a.date <= as_of]
    ignored = (
        (len(history.counts) - len(counts))
        + (len(history.adjustments) - len(adjustments))
        + sum(1 for rp in history.recorded_periods if rp.start > as_of)
    )
    if ignored:
        warnings.append(
            Issue(
                IssueCode.RECORDS_AFTER_AS_OF_IGNORED,
                f"{ignored} record(s) dated after {as_of.isoformat()} were ignored",
                as_of,
            )
        )

    # Recorded stockout days: flagged counts (single day) and recorded periods.
    recorded: list[_Comp] = []
    for c in counts:
        if c.is_stockout:
            recorded.append(_Comp(c.as_of_date, c.as_of_date, False, True))
    for rp in history.recorded_periods:
        if rp.start > as_of:
            continue
        open_end = rp.end is None or rp.end > as_of
        recorded.append(_Comp(rp.start, as_of if open_end else rp.end or as_of, open_end, True))

    # Merge counts per date; conflicting duplicates are inconsistent.
    by_date: dict[date, Quantity] = {}
    for c in sorted(counts, key=lambda x: (x.as_of_date, x.on_hand)):
        prev = by_date.get(c.as_of_date)
        if prev is not None and prev != c.on_hand:
            errors.append(
                Issue(
                    IssueCode.CONFLICTING_COUNTS,
                    f"counts on {c.as_of_date.isoformat()} disagree ({prev} vs {c.on_hand})",
                    c.as_of_date,
                )
            )
        by_date.setdefault(c.as_of_date, c.on_hand)

    def result(
        status: Status, derived: list[_Comp], unknown: list[_Comp], errs: list[Issue]
    ) -> SkuStockoutResult:
        stock = _merge([*derived, *recorded])
        unk = _merge(unknown)
        if granularity is Granularity.WEEKLY:
            stock = _merge(_snap_week(c) for c in stock)
            unk = _merge(_snap_week(c) for c in unk)
        unk = _merge(_subtract(unk, stock))
        return SkuStockoutResult(
            key,
            status,
            as_of,
            tuple(
                StockoutSpan(
                    c.start,
                    c.end,
                    c.open_ended,
                    PeriodSource.RECORDED if c.recorded else PeriodSource.DERIVED,
                )
                for c in stock
            ),
            tuple(UnknownSpan(c.start, c.end) for c in unk),
            tuple(errs),
            tuple(warnings),
        )

    if not by_date:
        errors.append(Issue(IssueCode.NO_STOCK_COUNTS, "no stock counts on or before as_of"))
        return result(Status.INSUFFICIENT_DATA, [], [], errors)
    if errors:
        return result(Status.INCONSISTENT, [], [], errors)

    ordered = sorted(by_date)
    first = ordered[0]
    if any(a.date < first for a in adjustments):
        warnings.append(
            Issue(
                IssueCode.ADJUSTMENT_BEFORE_FIRST_COUNT,
                "adjustments before the first count were not applied (level unknown)",
                first,
            )
        )
    adj_by_date: dict[date, Quantity] = {}
    for a in adjustments:
        adj_by_date[a.date] = adj_by_date.get(a.date, 0) + a.delta
    adj_dates = sorted(adj_by_date)

    derived: list[_Comp] = []
    unknown: list[_Comp] = []
    for i, d in enumerate(ordered):
        last = i == len(ordered) - 1
        seg_end = as_of if last else ordered[i + 1] - _ONE_DAY  # last day of this segment
        span_days = (as_of if last else ordered[i + 1]) - d
        level = by_date[d]
        if span_days.days > max_gap_days:
            if level == 0:
                derived.append(_Comp(d, d, False, False))
            if seg_end > d:
                unknown.append(_Comp(d + _ONE_DAY, seg_end, False, False))
            continue
        # Walk level changes inside (d, seg_end].
        cur_start = d
        for t in (x for x in adj_dates if d < x <= seg_end):
            if level == 0:
                derived.append(_Comp(cur_start, t - _ONE_DAY, False, False))
            level += adj_by_date[t]
            if level < 0:
                errors.append(
                    Issue(
                        IssueCode.NEGATIVE_LEVEL,
                        f"carried stock level is {level} on {t.isoformat()}",
                        t,
                    )
                )
            cur_start = t
        if level == 0:
            derived.append(_Comp(cur_start, seg_end, last, False))

    if errors:
        return result(Status.INCONSISTENT, [], [], errors)
    return result(Status.OK, derived, unknown, errors)


def derive_stockout_periods(
    histories: Sequence[SkuStockHistory],
    *,
    as_of: date | None = None,
    granularity: Granularity = Granularity.DAILY,
    max_gap_days: int = DEFAULT_MAX_GAP_DAYS,
) -> tuple[SkuStockoutResult, ...]:
    """Derive stockout periods for many series, sorted by key. Series stay separate.

    Raises ValueError if two histories share a key (a caller bug; never merged silently).
    """
    keys = [h.key for h in histories]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate series key in histories")
    return tuple(
        derive_sku_stockouts(h, as_of=as_of, granularity=granularity, max_gap_days=max_gap_days)
        for h in sorted(histories, key=lambda h: h.key)
    )
