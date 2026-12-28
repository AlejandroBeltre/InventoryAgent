"""The text of every alert, in the reader's language. Every code needs one."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from django.utils.translation import gettext_lazy as _

from .models import Code

MESSAGES: dict[str, Any] = {
    Code.FORECAST_RUN_FAILED: _("Forecast run %(run)s failed. Open the run to see why."),
    Code.FORECAST_RUN_PARTIAL: _(
        "Forecast run %(run)s ended with errors: %(failed)s of %(total)s items failed."
    ),
    Code.PROPOSAL_RUN_PARTIAL: _(
        "Proposal run %(run)s ended with errors: %(failed)s of %(total)s items have no plan "
        "because their forecast or calculation failed."
    ),
    Code.RISK_CHECK_FAILED: _(
        "Proposal run %(run)s: %(failed)s of %(total)s risk checks failed with an error. Their "
        "purchase orders count as high risk."
    ),
    Code.FORECAST_RUN_WITHOUT_RATES: _(
        "Forecast run %(run)s did not use the %(currency)s exchange rate, because recent rates "
        "are missing."
    ),
}


def render(code: str, params: Mapping[str, Any]) -> str:
    return str(MESSAGES[code]) % params
