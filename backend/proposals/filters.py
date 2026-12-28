"""Strict list filters of the proposal API. The same rules as `catalog.filters`."""

from __future__ import annotations

from catalog.filters import parse_bool_param

from engine.policy import PolicyStatus

from .models import STATUSES, State


def parse_waiting(param: str, raw: str) -> tuple[State, ...]:
    """`waiting=true` means that nobody decided yet and that it did not expire."""
    waiting = parse_bool_param(param, raw)
    return tuple(state for state in State if (state is State.PROPOSED) is waiting)


def parse_ordered(param: str, raw: str) -> tuple[str, ...]:
    """`ordered=false` means every item that is in no proposal, whatever the reason."""
    ordered = parse_bool_param(param, raw)
    return tuple(status for status in STATUSES if (status == PolicyStatus.ORDER) is ordered)
