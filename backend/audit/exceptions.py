from __future__ import annotations


class AuditError(Exception):
    """Base class for audit failures. Never caught inside the audit package."""


class AppendOnlyViolation(AuditError):
    """Something tried to change or remove an audit event. The log is append-only."""


class AuditNotInTransaction(AuditError):
    """record_event() was called outside transaction.atomic().

    An audit event must commit or roll back together with the mutation it describes.
    """


class InvalidAuditEvent(AuditError):
    """The event arguments are malformed (bad event type, non-JSON payload, ...)."""


class AuditWriteForbidden(AuditError):
    """An AuditEvent insert was attempted outside audit.services.record_event()."""


class PlatformAuditReadForbidden(AuditError):
    """The platform audit log (no tenant) was read outside its single named read path."""
