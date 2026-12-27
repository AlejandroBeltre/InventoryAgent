"""Generate a synthetic demo tenant as importable CSV files, and optionally load it (S2-10).

See docs/demo-data.md for the seeds and the steps. Operator command; there is no HTTP route.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction
from django.utils import timezone
from history.validation import parse_iso_date

from engine.synthetic import Archetype
from imports import demo


class Command(BaseCommand):
    help = (
        "Write the synthetic history of one demo tenant as CSV files that match the import "
        "templates: steady, intermittent and seasonal items, with injected stockouts. The same "
        "arguments always write the same files. With --tenant it also creates that NEW tenant "
        "and loads the files into it; add --empty to leave it without data, for importing the "
        "files by hand. It never changes an existing tenant."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--output", required=True, type=Path, help="Folder for the files; new or empty"
        )
        parser.add_argument("--seed", required=True, type=int, help="Any whole number")
        parser.add_argument(
            "--end-date",
            required=True,
            type=parse_iso_date,
            help="Last day of the history, YYYY-MM-DD, not in the future",
        )
        parser.add_argument("--catalog", choices=sorted(demo.CATALOGS), default="food")
        parser.add_argument("--skus", type=int, default=24, help="Number of items (default 24)")
        parser.add_argument(
            "--weeks", type=int, default=110, help="Length of the history (default 110)"
        )
        parser.add_argument(
            "--language",
            choices=[code for code, _ in settings.LANGUAGES],
            default="es",
            help="Language of the column headers (default es)",
        )
        parser.add_argument("--tenant", help="Slug of a new tenant to create and load")
        parser.add_argument("--tenant-name", help="Its name (default: the slug)")
        parser.add_argument(
            "--empty", action="store_true", help="Create the tenant without loading the data"
        )
        parser.add_argument(
            "--allow-production",
            action="store_true",
            help="Needed when DEBUG is off. The audit events of a demo tenant are permanent.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if not settings.DEBUG and not options["allow_production"]:
            raise CommandError(
                "DEBUG is off, so this may be production, where the audit events of a demo tenant "
                "can never be removed. Nothing was written. To go on, add --allow-production."
            )
        output: Path = options["output"]
        slug: str | None = options["tenant"]
        if slug is None and (options["empty"] or options["tenant_name"] is not None):
            raise CommandError("--empty and --tenant-name need --tenant.")
        if options["end_date"] > timezone.localdate():
            raise CommandError("--end-date is in the future.")
        if output.exists() and (not output.is_dir() or any(output.iterdir())):
            raise CommandError(f"{output} exists and is not an empty folder.")
        stored = None
        try:
            data = demo.generate(
                catalog=options["catalog"],
                seed=options["seed"],
                skus=options["skus"],
                weeks=options["weeks"],
                end_date=options["end_date"],
                language=options["language"],
            )
            # The files are written last, so a failure to write them undoes the tenant too.
            with transaction.atomic():
                if slug is not None:
                    tenant = demo.create_tenant(slug=slug, name=options["tenant_name"] or slug)
                    if not options["empty"]:
                        stored = demo.load(tenant, data.files)
                self._write(output, data.files)
        except demo.DemoRefused as exc:
            raise CommandError(str(exc)) from exc
        except OSError as exc:
            raise CommandError(f"The files could not be written: {exc}") from exc
        self._report(data, output)
        if slug is not None:
            self.stdout.write(f"tenant: {tenant.slug} (id {tenant.pk})")
            for entity, count in (stored or {}).items():
                self.stdout.write(f"  loaded {entity.value}: {count}")
            if stored is None:
                self.stdout.write("  no data loaded (--empty)")
            self.stdout.write("Next, give it an administrator: see docs/demo-data.md.")

    def _write(self, output: Path, files: tuple[demo.DemoFile, ...]) -> None:
        output.mkdir(parents=True, exist_ok=True)
        for file in files:
            (output / file.name).write_bytes(file.content)

    def _report(self, data: demo.DemoData, output: Path) -> None:
        for archetype in Archetype:
            items = [item for item in data.items if item.spec.archetype is archetype]
            stockouts = sum(len(item.history.stockouts()) for item in items)
            self.stdout.write(f"{archetype.value}: {len(items)} items, {stockouts} stockouts")
        for file in data.files:
            rows = file.content.count(b"\r\n") - 1
            self.stdout.write(f"{output / file.name}: {rows} rows")
