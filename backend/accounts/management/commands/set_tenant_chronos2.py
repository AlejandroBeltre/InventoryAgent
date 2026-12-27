"""Allow or stop the Chronos-2 forecasting model for one tenant (S3-04).

There is no settings screen yet (S6-03), so the platform operator runs this. This file only parses
arguments, calls one service function and prints its report.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from accounts.exceptions import BootstrapRefused
from accounts.services import set_tenant_chronos2


class Command(BaseCommand):
    help = (
        "Switch the Chronos-2 forecasting model on or off for a tenant. It is off by default. The "
        "machine that runs the forecasts needs the library and the weights, see README.md. "
        "Audited without an actor (system action)."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--tenant", required=True, help="Tenant slug or numeric id")
        switch = parser.add_mutually_exclusive_group(required=True)
        switch.add_argument("--on", action="store_true", dest="enabled")
        switch.add_argument("--off", action="store_false", dest="enabled")

    def handle(self, *args: Any, **options: Any) -> None:
        enabled: bool = options["enabled"]
        try:
            tenant = set_tenant_chronos2(tenant_ref=options["tenant"], enabled=enabled)
        except BootstrapRefused as exc:
            raise CommandError(f"Refused ({exc.code}): {exc}") from exc
        self.stdout.write(f"tenant: {tenant.slug} (id {tenant.pk})")
        self.stdout.write(f"chronos2: {'on' if enabled else 'off'}")
