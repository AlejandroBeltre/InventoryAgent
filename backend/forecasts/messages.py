"""Why a forecast run failed and why an item has no forecast, in the reader's language."""

from __future__ import annotations

from typing import Any

from django.utils.translation import gettext_lazy as _

from engine.forecasting import ForecastStatus

from .models import RunError

RUN_MESSAGES: dict[str, Any] = {
    RunError.NO_DEFAULT_LOCATION: _("The organisation has no default location."),
    RunError.NO_ACTIVE_ITEMS: _("There are no active items to forecast."),
    RunError.NO_FORECASTS: _("No item got a forecast, and at least one failed with an error."),
    RunError.RUN_FAILED: _("The forecast run stopped with an error."),
    RunError.TIMED_OUT: _("The forecast run took too long and was stopped."),
    RunError.STALLED: _("The forecast run stopped responding."),
    RunError.QUEUE_UNAVAILABLE: _("The forecast run could not be started."),
}

ITEM_MESSAGES: dict[str, Any] = {
    ForecastStatus.INSUFFICIENT_DATA: _("There is not enough data to forecast this item."),
    ForecastStatus.FAILED: _("The forecast of this item failed with an error."),
}
