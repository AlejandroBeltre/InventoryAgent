"""Where an uploaded file waits for the worker. The only module that knows it is the database.

The API and the worker are separate services, and a Railway volume cannot be attached to both. To
move the files elsewhere, replace these three functions; nothing else reads `ImportFile`.
"""

from __future__ import annotations

from .models import ImportFile, ImportJob


def save(job: ImportJob, content: bytes) -> None:
    ImportFile.objects.create(job=job, content=content)


def load(job: ImportJob) -> bytes:
    return bytes(ImportFile.objects.get(job=job).content)


def delete(job: ImportJob) -> None:
    ImportFile.objects.filter(job=job).delete()
