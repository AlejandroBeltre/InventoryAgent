"""S4-03 (FR-C4): the daily rates of the European Central Bank are fetched and kept, and a run says
when they were missing. A forecast uses them only if they won its backtest."""

from __future__ import annotations

import http.client
import io
import math
import os
import ssl
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
from typing import Any

import pytest
from alerts.models import Alert
from audit.models import AuditEvent
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, transaction
from exchange_rates import ecb, services
from exchange_rates.models import ExchangeRate
from exchange_rates.tasks import FetchFailed, fetch_exchange_rates
from forecasts.models import Forecast, ForecastRun
from forecasts.services import reproduce
from history.models import Sale
from tenants.context import tenant_context
from tenants.models import RateCurrency, Tenant

from tests.auth_helpers import platform_events
from tests.dates import last_full_day
from tests.harness.world import World
from tests.test_forecast_runs import get, make_item, outcomes, start
from tests.test_forecast_runs import tenant as tenant
from tests.test_holiday_covariates import set_country
from tests.test_model_choice import make_calibrated

HEADER = "KEY,FREQ,CURRENCY,CURRENCY_DENOM,EXR_TYPE,EXR_SUFFIX,TIME_PERIOD,OBS_VALUE"
NAME = "exchange_rate_usd"
# A day more or less makes no difference: it only has to be recent, and the same in all of a test.
RECENT = last_full_day() - timedelta(days=3)
DAYS = (date(2026, 12, 1), date(2026, 12, 28))  # asked for since, and today


def answer(*rows: tuple[str, str], currency: str = "USD") -> bytes:
    key = f"EXR.D.{currency}.EUR.SP00.A,D,{currency},EUR,SP00,A"
    return "\n".join([HEADER, *(f"{key},{day},{value}" for day, value in rows), ""]).encode()


# ---- the answer of the bank ----------------------------------------------------------------------


def test_the_rates_are_read_and_a_day_without_one_is_left_out() -> None:
    body = answer(("2026-12-23", "1.1712"), ("2026-12-24", ""), ("2026-12-25", "NaN"))
    assert ecb.parse_rates(body, "USD", *DAYS) == {date(2026, 12, 23): Decimal("1.1712")}


@pytest.mark.parametrize(
    "body",
    [
        b"<html>Down for maintenance</html>",
        answer(("2026-12-23", "1.1"), currency="GBP"),
        answer(("2026-12", "1.1")),
        answer(("2026-12-23", "0")),
        answer(("2026-12-23", "-1.1")),
        answer(("2026-12-23", "Infinity")),
        answer(("2026-12-23", "abc")),
        answer(("2026-12-23", "1.1"), ("2026-12-23", "1.2")),
        b"\xff\xfe\x00",
        HEADER.encode() + b"\nshort,D",
    ],
)
def test_an_answer_that_is_not_the_expected_one_is_refused(body: bytes) -> None:
    with pytest.raises(ecb.RatesUnavailable) as refused:
        ecb.parse_rates(body, "USD", *DAYS)
    assert refused.value.reason in {"unexpected_answer", "empty"}


class _Socket:
    def __init__(self, answer: bytes) -> None:
        self._answer = answer

    def makefile(self, mode: str) -> io.BytesIO:
        return io.BytesIO(self._answer)


class Bank:
    """What the bank sends, read by the real HTTP code of Python."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.error: Exception | None = None
        self.raw = sent(answer((RECENT.isoformat(), "1.1712")))

    def connect(self, host: str, *, timeout: float, context: ssl.SSLContext) -> Any:
        assert host == "data-api.ecb.europa.eu" and timeout > 0
        assert context.verify_mode is ssl.CERT_REQUIRED and context.check_hostname
        return self

    def request(self, method: str, path: str, headers: dict[str, str]) -> None:
        if self.error:
            raise self.error
        self.asked.append(path)

    def getresponse(self) -> http.client.HTTPResponse:
        response = http.client.HTTPResponse(_Socket(self.raw))  # type: ignore[arg-type]
        response.begin()
        return response

    def close(self) -> None:
        pass


def sent(body: bytes, status: str = "200 OK", length: int | None = -1) -> bytes:
    size = len(body) if length == -1 else length
    header = "" if size is None else f"Content-Length: {size}\r\n"
    return f"HTTP/1.1 {status}\r\n{header}\r\n".encode() + body


@pytest.fixture
def bank(monkeypatch: pytest.MonkeyPatch) -> Bank:
    found = Bank()
    monkeypatch.setattr(http.client, "HTTPSConnection", found.connect)
    return found


def test_only_the_missing_days_are_asked_for(bank: Bank) -> None:
    since = RECENT - timedelta(days=14)
    assert ecb.fetch_rates("USD", since) == {RECENT: Decimal("1.1712")}
    assert bank.asked == [
        "/service/data/EXR/D.USD.EUR.SP00.A"
        f"?startPeriod={since.isoformat()}&detail=dataonly&format=csvdata"
    ]


BODY = answer((RECENT.isoformat(), "1.1834")).rstrip()
CHUNKED = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (sent(b"private", "503 Down"), "http_503"),
        (sent(b"", "302 Found"), "http_302"),
        (sent(b"x" * (ecb.MAX_BYTES + 1)), "too_large"),
        (sent(BODY[:-3], length=len(BODY)), "incomplete"),  # it ends in 1.1
        (sent(BODY, length=None), "incomplete"),  # nothing tells whether it is whole
        (CHUNKED + b"%x\r\n" % len(BODY) + BODY[:-3], "no_connection"),
        (b"not http", "no_connection"),
    ],
)
def test_a_failed_download_has_a_reason(bank: Bank, raw: bytes, reason: str) -> None:
    bank.raw = raw
    with pytest.raises(ecb.RatesUnavailable) as refused:
        ecb.fetch_rates("USD", RECENT)
    assert (refused.value.reason, str(refused.value)) == (reason, reason)


def test_an_answer_in_chunks_is_read_whole(bank: Bank) -> None:
    half = len(BODY) // 2
    parts = b"".join(b"%x\r\n%s\r\n" % (len(p), p) for p in (BODY[:half], BODY[half:]))
    bank.raw = CHUNKED + parts + b"0\r\n\r\n"
    assert ecb.fetch_rates("USD", RECENT) == {RECENT: Decimal("1.1834")}


def test_no_connection_and_a_slow_answer(bank: Bank, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ecb, "DEADLINE_SECONDS", -1)
    with pytest.raises(ecb.RatesUnavailable, match="too_slow"):
        ecb.fetch_rates("USD", RECENT)
    bank.error = TimeoutError("private")
    with pytest.raises(ecb.RatesUnavailable, match="^no_connection$"):
        ecb.fetch_rates("USD", RECENT)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("day", "rate"),
    [
        (date(9999, 12, 31), "1.1"),
        (RECENT + timedelta(days=30), "1.1"),
        (RECENT - services.OVERLAP - timedelta(days=1), "1.1"),  # before what was asked for
        (RECENT, "1e30"),
        (RECENT, "1e-9"),
    ],
)
def test_a_day_or_rate_that_cannot_be_is_refused_and_recorded(
    bank: Bank, day: date, rate: str
) -> None:
    ExchangeRate.objects.create(currency="USD", date=RECENT, rate="1.1")
    bank.raw = sent(answer((day.isoformat(), rate)))
    with pytest.raises(ecb.RatesUnavailable, match="unexpected_answer"):
        services.refresh("USD")
    assert ExchangeRate.objects.get().rate == Decimal("1.1")
    assert recorded() == [
        ("exchange_rates.fetch_failed", {"currency": "USD", "reason": "unexpected_answer"})
    ]


@pytest.mark.skipif(not os.environ.get("ECB_TESTS"), reason="asks the real service")
def test_the_real_service_answers_as_expected() -> None:
    today = date.today()
    rates = ecb.fetch_rates("USD", today - timedelta(days=30))
    assert len(rates) >= 15
    assert max(rates) >= today - services.MAX_AGE
    assert all(Decimal("0.5") < rate < 2 for rate in rates.values())
    assert min(ecb.fetch_rates("USD", services.FIRST_DAY)) == date(2010, 1, 4)


# ---- the stored rates ----------------------------------------------------------------------------


def recorded() -> list[tuple[str, dict[str, Any]]]:
    kinds = ("exchange_rates.fetched", "exchange_rates.fetch_failed")
    rows = sorted((row for kind in kinds for row in platform_events(kind)), key=lambda r: r.pk)
    return [(row.event_type, row.payload) for row in rows]


@pytest.mark.django_db
def test_a_fetch_adds_corrects_and_records_what_it_did(monkeypatch: pytest.MonkeyPatch) -> None:
    published = {date(2026, 12, 22): Decimal("1.17"), date(2026, 12, 23): Decimal("1.18")}
    asked = []

    def fetch(currency: str, since: date) -> dict[date, Decimal]:
        asked.append((currency, since))
        return dict(published)

    monkeypatch.setattr(ecb, "fetch_rates", fetch)
    assert fetch_exchange_rates() == 2
    assert fetch_exchange_rates() == 0  # nothing new, nothing recorded
    published |= {date(2026, 12, 23): Decimal("1.19"), date(2026, 12, 24): Decimal("1.2")}
    assert fetch_exchange_rates() == 2
    assert asked == [("USD", services.FIRST_DAY), *[("USD", date(2026, 12, 9))] * 2]
    stored = ExchangeRate.objects.order_by("date").values_list("rate", flat=True)
    assert list(stored) == [Decimal("1.17"), Decimal("1.19"), Decimal("1.2")]
    assert recorded() == [
        ("exchange_rates.fetched", {"currency": "USD", "added": 2, "corrected": 0}),
        ("exchange_rates.fetched", {"currency": "USD", "added": 1, "corrected": 1}),
    ]


@pytest.mark.django_db
def test_a_failed_fetch_is_recorded_and_fails_the_task(monkeypatch: pytest.MonkeyPatch) -> None:
    ExchangeRate.objects.create(currency="USD", date=date(2026, 12, 22), rate=1)

    def fetch(currency: str, since: date) -> Any:
        raise ecb.RatesUnavailable("http_503")

    monkeypatch.setattr(ecb, "fetch_rates", fetch)
    with pytest.raises(FetchFailed, match="USD: http_503"):
        fetch_exchange_rates()
    assert ExchangeRate.objects.count() == 1
    assert recorded() == [
        ("exchange_rates.fetch_failed", {"currency": "USD", "reason": "http_503"})
    ]


@pytest.mark.django_db
def test_rates_that_end_too_early_are_not_used() -> None:
    day = date(2026, 12, 27)
    with pytest.raises(services.RatesNotCurrent):
        services.rates_until("USD", day)
    ExchangeRate.objects.create(currency="USD", date=day - services.MAX_AGE, rate="1.17")
    ExchangeRate.objects.create(currency="USD", date=day + timedelta(days=1), rate="1.5")
    assert services.rates_until("USD", day) == {day - services.MAX_AGE: 1.17}
    with pytest.raises(services.RatesNotCurrent):
        services.rates_until("USD", day - timedelta(days=8))


@pytest.mark.django_db
def test_the_database_refuses_a_second_or_an_impossible_rate() -> None:
    ExchangeRate.objects.create(currency="USD", date=date(2026, 12, 22), rate=1)
    for day, rate in ((22, 2), (23, 0)):
        with pytest.raises(IntegrityError), transaction.atomic():
            ExchangeRate.objects.create(currency="USD", date=date(2026, 12, day), rate=rate)


# ---- the run -------------------------------------------------------------------------------------


def wave(day: date) -> float:
    """A rate that moves in long steps, so that repeating the last value is a good guess."""
    return 1.3 if (day.toordinal() // 84) % 2 else 1.0


def store_rates(until: date) -> None:
    days = [until - timedelta(days=i) for i in range(900)]
    ExchangeRate.objects.bulk_create(
        ExchangeRate(currency="USD", date=d, rate=Decimal(str(wave(d)))) for d in days
    )


def set_rate(tenant: str, *choice: str) -> str:
    out = StringIO()
    call_command("set_tenant_exchange_rate", "--tenant", tenant, *choice, stdout=out)
    return out.getvalue()


def test_a_run_offers_the_rate_to_the_items_with_a_backtest(world: World, tenant: Tenant) -> None:
    item = make_calibrated(tenant, "YEAR")
    make_item(tenant, "YOUNG")
    set_rate(tenant.slug, "--currency", "USD")
    set_country(tenant.slug, "DO")
    store_rates(last_full_day())
    with tenant_context(tenant):
        for sale in Sale.objects.filter(item=item):
            sunday = sale.date + timedelta(days=6)
            Sale.objects.filter(pk=sale.pk).update(quantity=round(40 * wave(sunday) ** 3))
    run = start(world).json()
    assert (run["status"], run["exchange_rate_currency"], run["exchange_rate_status"]) == (
        "succeeded",
        "USD",
        "available",
    )
    assert outcomes(world, run)["YOUNG"]["covariates"] == []
    assert get(world, "alerts:alert-list") == []
    with tenant_context(tenant):
        row = Forecast.objects.get(item=item)
        assert row.backtest is not None
        calendar = ["holidays", "holidays_next_week", "month_end"]
        assert [m["covariates"] for m in row.backtest.results if m["name"] == "arima_011"] == [
            [],
            calendar,
            [*calendar, NAME],
        ]
        offered = row.backtest.inputs["covariates"][-1]
        assert (offered["name"], offered["known_ahead"]) == (NAME, False)
        assert offered["past"][0] == 100
        assert len(set(offered["future"])) == 1  # nobody knows the next rates
        assert math.isclose(offered["future"][0], offered["past"][-1])
        assert reproduce(row).matches


@pytest.mark.parametrize("days_old", [None, 8])
def test_a_run_without_recent_rates_says_so_and_goes_on(
    world: World, tenant: Tenant, days_old: int | None
) -> None:
    make_calibrated(tenant, "YEAR")
    set_rate(tenant.slug, "--currency", "USD")
    if days_old is not None:
        store_rates(last_full_day() - timedelta(days=days_old))
    run = start(world).json()
    assert (run["status"], run["exchange_rate_status"]) == ("succeeded", "unavailable")
    assert outcomes(world, run)["YEAR"]["covariates"] == []
    (alert,) = get(world, "alerts:alert-list")
    assert alert["code"] == "forecast_run_without_rates"
    assert alert["params"] == {"run": run["id"], "currency": "USD"}
    assert "did not use the USD exchange rate" in alert["message"]


def test_a_tenant_without_an_exchange_rate_gets_no_alert(world: World, tenant: Tenant) -> None:
    make_calibrated(tenant, "YEAR")
    run = start(world).json()
    assert (run["exchange_rate_currency"], run["exchange_rate_status"]) == ("", "")
    with tenant_context(tenant):
        assert not Alert.objects.exists()
        run_row = ForecastRun.objects.get()
        run_row.exchange_rate_status = "available"
        with pytest.raises(IntegrityError), transaction.atomic():
            run_row.save()


# ---- the choice of the tenant --------------------------------------------------------------------


@pytest.mark.django_db
def test_the_choice_belongs_to_one_tenant_and_is_audited(world: World) -> None:
    a, b = world.a.tenant, world.b.tenant
    assert "exchange rate: USD (before: none)" in set_rate(a.slug, "--currency", "USD")
    a.refresh_from_db()
    b.refresh_from_db()
    assert (a.exchange_rate_currency, b.exchange_rate_currency) == ("USD", None)
    assert "exchange rate: none (before: USD)" in set_rate(a.slug, "--off")
    with tenant_context(a):
        events = AuditEvent.objects.filter(event_type="tenant.exchange_rate_changed").order_by("id")
        assert [e.payload["changes"]["exchange_rate_currency"] for e in events] == [
            {"old": None, "new": "USD"},
            {"old": "USD", "new": None},
        ]
    for currency in ("DOP", "EUR", "usd"):  # the bank has no Dominican peso
        with pytest.raises(CommandError, match="currency_unknown"):
            set_rate(b.slug, "--currency", currency)
    with pytest.raises(CommandError, match="no_change"):
        set_rate(b.slug, "--off")
    Tenant.objects.filter(pk=b.pk).update(is_active=False)
    with pytest.raises(CommandError, match="tenant_inactive"):
        set_rate(b.slug, "--currency", "USD")
    assert "DOP" not in RateCurrency.values
