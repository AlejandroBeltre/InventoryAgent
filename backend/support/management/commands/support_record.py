"""Delete or restore client records as support (S2-22).

Procedure: docs/runbooks/support-deletion.md.
Parses arguments, calls one function of support.services and prints the result; every rule lives
there. The output shows client data: use a trusted terminal.
"""

from __future__ import annotations

import json
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from support.services import (
    RECORD_MODELS,
    SupportRefused,
    delete_records,
    list_deleted,
    restore_records,
)


class Command(BaseCommand):
    help = (
        "Mark client records deleted, restore them, or list the deleted ones. Without --apply, "
        "delete and restore only show what would happen. The reason, ticket and operator go into "
        "the tenant's own audit log for good, and the client can export it."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("action", choices=["delete", "restore", "list-deleted"])
        parser.add_argument("--tenant", required=True, help="Tenant slug")
        parser.add_argument("--kind", required=True, choices=list(RECORD_MODELS))
        parser.add_argument("--id", type=int, action="append", default=[], dest="ids")
        parser.add_argument("--reason", default="", help="Why, in words the client may read")
        parser.add_argument("--ticket", default="", help="Reference of the client's request")
        parser.add_argument("--operator", default="", help="Who is running this command")
        parser.add_argument("--apply", action="store_true", help="Write; otherwise a dry run")

    def handle(self, *args: Any, **options: Any) -> None:
        action = options["action"]
        try:
            if action == "list-deleted":
                report = list_deleted(tenant_slug=options["tenant"], kind=options["kind"])
            else:
                run = delete_records if action == "delete" else restore_records
                report = run(
                    tenant_slug=options["tenant"],
                    kind=options["kind"],
                    ids=options["ids"],
                    reason=options["reason"],
                    ticket=options["ticket"],
                    operator=options["operator"],
                    apply=options["apply"],
                )
        except SupportRefused as exc:
            raise CommandError(f"Refused ({exc.code}), nothing was written: {exc}") from exc
        self.stdout.write(f"tenant: {report.tenant_slug} ({report.tenant_name})")
        for record in report.records:
            deleted = record.deleted_at.isoformat() if record.deleted_at else "no"
            values = json.dumps(record.values, ensure_ascii=True)
            self.stdout.write(f"{report.kind} {record.pk} deleted: {deleted} {values}")
        self.stdout.write(f"records: {len(report.records)}")
        if action == "list-deleted":
            return
        if report.applied:
            self.stdout.write(f"DONE: {action}. Audit correlation id: {report.correlation_id}")
        else:
            self.stdout.write(f"DRY RUN: nothing was written. Add --apply to {action}.")
