"""Create a user with no membership: `python manage.py create_user <email>`.

The password is read with getpass (prompted twice) or, for scripts, from standard input
with --password-stdin. It is NEVER taken from the command line or from the environment,
so it cannot appear in a process list, shell history or an environment dump. Nothing
secret is printed. Run by the human operator only; there is no HTTP signup.
"""

from __future__ import annotations

import getpass
import sys
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from accounts.user_services import (
    DuplicateUserError,
    InvalidEmailError,
    UserCreationError,
    WeakPasswordError,
    create_user_account,
)


class Command(BaseCommand):
    help = "Create a user with no tenant membership. The password is read interactively."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("email")
        parser.add_argument(
            "--password-stdin",
            action="store_true",
            help="read the password from the first line of standard input (never from argv)",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if options["password_stdin"]:
            password = sys.stdin.readline().rstrip("\r\n")
        else:
            password = getpass.getpass("Password: ")
            if getpass.getpass("Password (again): ") != password:
                raise CommandError("The two passwords do not match.")
        try:
            user = create_user_account(email=options["email"], password=password)
        except InvalidEmailError as exc:
            raise CommandError(str(exc)) from exc
        except WeakPasswordError as exc:
            raise CommandError("Password rejected: " + " ".join(exc.messages)) from exc
        except DuplicateUserError as exc:
            raise CommandError("A user with this email already exists.") from exc
        except UserCreationError as exc:  # pragma: no cover - future subclasses stay loud
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"Created user id={user.pk} with no membership.")
