"""The daily reference rates of the European Central Bank, from its public data service.

The rates are published around 16:00 Central European Time on working days, for information only. No
key is needed. Whatever is not exactly the expected answer raises RatesUnavailable: nothing is
guessed and no other source takes its place.
"""

from __future__ import annotations

import csv
import http.client
import io
import ssl
import time
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

HOST = "data-api.ecb.europa.eu"
TIMEOUT_SECONDS = 30  # without an answer; also between two parts of it
DEADLINE_SECONDS = 90  # for the whole answer
MAX_BYTES = 5_000_000  # the whole history of a currency is far below this
DECIMALS = Decimal("0.000001")  # what the table keeps
MAX_RATE = Decimal(1_000_000)  # no currency is near it; far below what the column holds
_NO_RATE = {"", "NaN"}  # how a day without a rate is written


class RatesUnavailable(Exception):
    """`reason` is a short code from this module, never text from the server."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _download(path: str) -> bytes:
    """Redirects are not followed: another address is not the source that was chosen."""
    connection = http.client.HTTPSConnection(
        HOST, timeout=TIMEOUT_SECONDS, context=ssl.create_default_context()
    )
    try:
        connection.request("GET", path, headers={"Accept": "text/csv"})
        response = connection.getresponse()
        if response.status != http.client.OK:
            raise RatesUnavailable(f"http_{response.status}")
        body = _read(response)
    except (OSError, http.client.HTTPException) as exc:
        raise RatesUnavailable("no_connection") from exc
    finally:
        connection.close()
    return body


def _read(response: http.client.HTTPResponse) -> bytes:
    """The whole answer. One that was cut off could end in half a number, and still look right."""
    deadline = time.monotonic() + DEADLINE_SECONDS
    body = b""
    while part := response.read1(65536):  # raises if an answer in chunks is cut off
        body += part
        if len(body) > MAX_BYTES:
            raise RatesUnavailable("too_large")
        if time.monotonic() > deadline:
            raise RatesUnavailable("too_slow")
    # `length` is what is still missing of the announced size; None if none was announced.
    if not response.chunked and response.length != 0:
        raise RatesUnavailable("incomplete")
    return body


def fetch_rates(currency: str, since: date) -> dict[date, Decimal]:
    """How much of `currency` one euro bought, per day from `since` on. Never empty."""
    path = (
        f"/service/data/EXR/D.{currency}.EUR.SP00.A"
        f"?startPeriod={since.isoformat()}&detail=dataonly&format=csvdata"
    )
    return parse_rates(_download(path), currency, since, datetime.now(UTC).date())


def parse_rates(body: bytes, currency: str, since: date, today: date) -> dict[date, Decimal]:
    """The rates in the answer, each from a day that was asked for."""
    rates: dict[date, Decimal] = {}
    try:
        for row in csv.DictReader(io.StringIO(body.decode("utf-8-sig"))):
            if (row["CURRENCY"], row["CURRENCY_DENOM"], row["FREQ"]) != (currency, "EUR", "D"):
                raise RatesUnavailable("unexpected_answer")
            if row["OBS_VALUE"] in _NO_RATE:
                continue
            day, rate = date.fromisoformat(row["TIME_PERIOD"]), Decimal(row["OBS_VALUE"])
            if day in rates or not since <= day <= today or not rate.is_finite():
                raise RatesUnavailable("unexpected_answer")
            if not 0 < rate < MAX_RATE or not (rate := rate.quantize(DECIMALS)):
                raise RatesUnavailable("unexpected_answer")
            rates[day] = rate
    except (KeyError, TypeError, ValueError, InvalidOperation, csv.Error) as exc:
        raise RatesUnavailable("unexpected_answer") from exc
    if not rates:
        raise RatesUnavailable("empty")
    return rates
