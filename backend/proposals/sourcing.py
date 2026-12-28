"""Which supplier gets the order of an item. The only place that decides it."""

from __future__ import annotations

from collections.abc import Collection

from catalog.models import SupplierPart


def choose_part(parts: Collection[SupplierPart]) -> SupplierPart | None:
    """The lowest unit cost, then the shortest lead time, then the oldest part. None without parts.

    A proposed default, not confirmed by the owner. The caller passes active parts of active
    suppliers only. Any choice among them fits the forecast, whose horizon covers the longest lead
    time of those that existed when it was made. A part that got slower or was added after it can
    need more weeks, and then the plan says FORECAST_TOO_SHORT.
    """
    return min(parts, key=lambda p: (p.unit_cost, p.lead_time_days, p.pk), default=None)
