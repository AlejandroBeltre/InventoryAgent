"""Create the FIRST admin of a tenant that has none (S2-18).

This file deliberately only parses arguments, calls one service function and prints
its report. It touches no model; every rule lives in accounts.services.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from accounts.exceptions import BootstrapReadbackFailed, BootstrapRefused
from accounts.services import bootstrap_first_admin


class Command(BaseCommand):
    help = (
        "Create the first admin of a tenant that has no active admin, for an EXISTING user.\n"
        "Usage: python manage.py <this command> --tenant <slug-or-id> --email <email> "
        "[--dry-run]\n"
        "Refuses (non-zero exit, nothing written) for: unknown or inactive tenant, unknown "
        "or inactive user, tenant already administered, user already in a tenant. "
        "It never creates users and never prints credentials. --dry-run runs every check "
        "and the write, then rolls everything back. The audit event has no actor "
        "(system action).\n"
        "The new admin must set up MFA before signing in: run mfa_enrolment_link next.\n"
        "Always run with --dry-run first. A dry run, and a refusal that reaches the insert, "
        "still consume Postgres sequence values, so the new row and audit event ids can skip "
        "numbers. A numeric --tenant is read as an id (0001 is id 1) unless a slug matches "
        "it; if a number is both one tenant's slug and another's id the command refuses."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--tenant", required=True, help="Tenant slug or numeric id")
        parser.add_argument("--email", required=True, help="Email of an existing user")
        parser.add_argument(
            "--dry-run", action="store_true", help="Check everything, write nothing"
        )

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            report = bootstrap_first_admin(
                tenant_ref=options["tenant"],
                email=options["email"],
                dry_run=options["dry_run"],
            )
        except BootstrapRefused as exc:
            raise CommandError(f"Refused ({exc.code}): {exc}") from exc
        except BootstrapReadbackFailed as exc:
            raise CommandError(str(exc)) from exc
        for line in report.lines():
            self.stdout.write(line)
