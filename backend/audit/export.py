"""The audit log of the current tenant as a CSV file (FR-A5, AC-8).

* Every event of the tenant, oldest first, read in one statement: no event is left out, and none
  is half written. The file is complete before the first byte is sent, so a failure on the way is an
  error and never a shorter file that looks whole.
* Events that belong to no tenant (the platform log, audit/README.md) are not in it.
* The file is built on disk and the events are read in chunks, because the log only grows.
* Who did it: the email of the actor, or nobody. A deletion or restore by support has no actor but
  a name that the operator gave and nobody checked. It has its own column and is never shown as a
  user or as the system.
"""

from __future__ import annotations

import csv
import io
import tempfile
from collections.abc import Iterator
from datetime import UTC
from typing import IO, Any

from django.utils.translation import gettext as _

from core.downloads import BOM, spreadsheet_safe, spreadsheet_safe_json

from .models import AuditEvent

CHUNK = 2000
DECLARED_OPERATOR = "declared_operator"  # payload key written by support.services


def _header() -> list[str]:
    return [
        _("Event number"),
        _("Date and time (UTC)"),
        _("Event"),
        _("Done by"),
        _("User number"),
        _("Support operator (name not verified)"),
        _("Record type"),
        _("Record number"),
        _("Group"),
        _("Details (JSON)"),
    ]


def _rows() -> Iterator[list[Any]]:
    nobody, support = _("System or not signed in"), _("Support")
    events = AuditEvent.objects.order_by("pk").values_list(
        "pk",
        "created_at",
        "event_type",
        "actor_id",
        "actor__email",
        "target_model",
        "target_id",
        "correlation_id",
        "payload",
    )
    for pk, at, kind, actor, email, model, target, group, payload in events.iterator(CHUNK):
        operator = payload.get(DECLARED_OPERATOR)
        if actor is not None:
            done_by = spreadsheet_safe(email)
        else:
            done_by = nobody if operator is None else support
        yield [
            pk,
            at.astimezone(UTC).isoformat(timespec="microseconds"),
            kind,
            done_by,
            actor,
            "" if operator is None else spreadsheet_safe(str(operator)),
            model,
            spreadsheet_safe(target),
            spreadsheet_safe(group),
            spreadsheet_safe_json(payload),
        ]


def write_csv() -> IO[bytes]:
    """An open temporary file, at its start. Closing it deletes it."""
    file = tempfile.TemporaryFile()  # noqa: SIM115 - the response closes it
    try:
        text = io.TextIOWrapper(file, encoding="utf-8", newline="")
        text.write(BOM)
        writer = csv.writer(text)
        writer.writerow(_header())
        writer.writerows(_rows())
        text.detach()  # flushes, and leaves the file open
        file.seek(0)
    except BaseException:
        file.close()
        raise
    return file
