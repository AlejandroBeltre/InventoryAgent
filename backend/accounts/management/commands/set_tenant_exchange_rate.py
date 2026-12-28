"""Let a tenant's forecasts use an exchange rate, or stop it (S4-03).

There is no settings screen yet (S6-03), so the platform operator runs this. This file only parses
arguments, calls one service function and prints its report.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from accounts.exceptions import BootstrapRefused
from accounts.services import set_tenant_exchange_rate


class Command(BaseCommand):
    help = (
        "Choose the currency whose rate against the euro a tenant's forecasts may use, or --off. "
        "It is off by default. An item uses it only where it makes the forecast better. No amount "
        "is converted with it. Audited without an actor (system action)."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--tenant", required=True, help="Tenant slug or numeric id")
        choice = parser.add_mutually_exclusive_group(required=True)
        choice.add_argument("--currency", help="ISO 4217 code: USD")
        choice.add_argument("--off", action="store_const", const=None, dest="currency")

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            tenant, previous = set_tenant_exchange_rate(
                tenant_ref=options["tenant"], currency=options["currency"]
            )
        except BootstrapRefused as exc:
            raise CommandError(f"Refused ({exc.code}): {exc}") from exc
        self.stdout.write(f"tenant: {tenant.slug} (id {tenant.pk})")
        now = options["currency"] or "none"
        self.stdout.write(f"exchange rate: {now} (before: {previous or 'none'})")
