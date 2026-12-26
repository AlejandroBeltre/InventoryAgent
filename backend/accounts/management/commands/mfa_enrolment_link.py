"""Issue a one-time MFA enrolment link as the platform operator (S2-26).

For the cases no administrator can solve: a new tenant's first administrator (administrators must
have MFA, so run this after the bootstrap command), or an only administrator who lost their
authenticator and recovery codes. This file only parses arguments, calls one service
function and prints the link; every rule lives in accounts.services.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from accounts.exceptions import BootstrapRefused
from accounts.services import operator_mfa_link


class Command(BaseCommand):
    help = (
        "Print a one-time MFA enrolment link for an active member of a tenant. It replaces any "
        "earlier link. The link is a credential: hand it over in person or over a trusted "
        "channel, after checking who is asking, and clear it from the terminal. With --reset "
        "the member's authenticator and recovery codes are removed and every session ends first. "
        "Audited without an actor (system action)."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--tenant", required=True, help="Tenant slug or numeric id")
        parser.add_argument("--email", required=True, help="Email of the member")
        parser.add_argument(
            "--reset", action="store_true", help="Remove the member's current MFA first"
        )

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            link = operator_mfa_link(
                tenant_ref=options["tenant"], email=options["email"], reset=options["reset"]
            )
        except BootstrapRefused as exc:
            raise CommandError(f"Refused ({exc.code}): {exc}") from exc
        self.stdout.write(f"link: {link.url}")
        self.stdout.write(f"expires: {link.expires_at.isoformat()}")
