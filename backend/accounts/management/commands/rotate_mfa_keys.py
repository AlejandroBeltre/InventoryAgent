"""Move stored TOTP secrets to the active MFA_ENCRYPTION_KEY: `python manage.py rotate_mfa_keys`.

Dry run by default: it opens every secret that is not on the active key (so a missing old key or
a damaged row fails loudly), reports how many would move, and writes nothing. `--apply` moves
them and records one platform audit event. Only counts are printed, never a secret or a key.
Run it by the human operator after adding the new key (the old one stays in
MFA_PREVIOUS_ENCRYPTION_KEYS) until it reports 0; then the old key can be removed.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from accounts import mfa, mfa_crypto


class Command(BaseCommand):
    help = "Re-encrypt MFA secrets under the active key. Dry run unless --apply is given."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--apply", action="store_true", help="write the changes")

    def handle(self, *args: Any, **options: Any) -> None:
        apply = bool(options["apply"])
        try:
            count = mfa.reencrypt_all(dry_run=not apply)
        except mfa_crypto.MfaCryptoError as exc:
            raise CommandError(f"a stored secret could not be opened: {exc}") from exc
        active = mfa_crypto.active_key_id()
        verb = "re-encrypted" if apply else "would be re-encrypted"
        self.stdout.write(f"{count} secret(s) {verb} to key id {active!r}.")
        if not apply and count:
            self.stdout.write("Dry run: nothing was written. Run again with --apply.")
