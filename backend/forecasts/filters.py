"""Strict list filters of the forecast API. The same rules as `catalog.filters`."""

from __future__ import annotations

from catalog.filters import parse_bool_param

from .models import COMPLETED, RunStatus


def parse_completed(param: str, raw: str) -> tuple[RunStatus, ...]:
    """`completed=true` means that the run has the outcome of every item."""
    if parse_bool_param(param, raw):
        return COMPLETED
    return tuple(status for status in RunStatus if status not in COMPLETED)
