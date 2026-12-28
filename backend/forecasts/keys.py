"""The key that ties an engine result to its rows."""

from __future__ import annotations

from engine.stockouts import SeriesKey


def series_key(item_id: int, location_id: int) -> SeriesKey:
    """The key to build the engine's inputs with."""
    return SeriesKey(str(item_id), str(location_id))
