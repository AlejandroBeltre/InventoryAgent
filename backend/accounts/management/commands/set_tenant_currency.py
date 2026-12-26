"""Choose the currency of a tenant's costs and prices (S2-34).

There is no settings screen yet (S6-03), so the platform operator runs this when a tenant is set
up. This file only parses arguments, calls one service function and prints its report.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from accounts.exceptions import BootstrapRefused
from accounts.services import set_tenant_currency


class Command(BaseCommand):
    help = (
        "Set the currency shown beside every cost and price of a tenant: DOP, USD or EUR. "
        "Amounts are never converted: the first choice also names the amounts already stored. "
        "Refuses to change a currency that is already set unless "
        "--replace is given. Audited without an actor (system action)."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--tenant", required=True, help="Tenant slug or numeric id")
        parser.add_argument("--currency", required=True, help="DOP, USD or EUR")
        parser.add_argument(
            "--replace",
            action="store_true",
            help="Relabel a tenant that already has a currency (amounts stay as they are)",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            tenant, previous = set_tenant_currency(
                tenant_ref=options["tenant"],
                currency_code=options["currency"],
                replace=options["replace"],
            )
        except BootstrapRefused as exc:
            raise CommandError(f"Refused ({exc.code}): {exc}") from exc
        self.stdout.write(f"tenant: {tenant.slug} (id {tenant.pk})")
        self.stdout.write(f"currency: {options['currency']} (before: {previous or 'none'})")
