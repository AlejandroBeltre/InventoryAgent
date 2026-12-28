"""Choose the country whose public holidays a tenant's forecasts may use (S4-02).

There is no settings screen yet (S6-03), so the platform operator runs this when a tenant is set
up. This file only parses arguments, calls one service function and prints its report.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from accounts.exceptions import BootstrapRefused
from accounts.services import set_tenant_country


class Command(BaseCommand):
    help = (
        "Set the country of a tenant's holiday calendar. The next forecast run can use its public "
        "holidays, for the items where they make the forecast better. Without a country no "
        "forecast uses holidays. Audited without an actor (system action)."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--tenant", required=True, help="Tenant slug or numeric id")
        parser.add_argument("--country", required=True, help="ISO 3166-1 alpha-2 code, as in DO")

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            tenant, previous = set_tenant_country(
                tenant_ref=options["tenant"], country_code=options["country"]
            )
        except BootstrapRefused as exc:
            raise CommandError(f"Refused ({exc.code}): {exc}") from exc
        self.stdout.write(f"tenant: {tenant.slug} (id {tenant.pk})")
        self.stdout.write(f"country: {options['country']} (before: {previous or 'none'})")
