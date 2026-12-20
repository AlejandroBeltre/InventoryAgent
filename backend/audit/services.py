"""The single entry point for writing audit events, plus diff helpers.

CONTRACT for every task that mutates data (CLAUDE.md rule 5):

* Call `record_event(...)` inside the SAME `transaction.atomic()` block as the
  mutation. It raises AuditNotInTransaction otherwise, so event and mutation commit
  or roll back together. If it fails, the mutation fails: never wrap it in
  try/except, and never write the event "later".
* A tenant context must be active (the event is tenant-owned).
* `event_type` is dotted lowercase, `<domain>.<verb>`: `item.created`,
  `proposal.edited`, `po.approved`, `settings.changed`, `membership.role_changed`.
* `payload` holds what changed, JSON-serialisable (Decimal, datetime, UUID are
  handled). For model changes use `snapshot()` / `diff_snapshots()` or the
  `record_created` / `record_updated` / `record_deleted` helpers. Never put
  secrets in a payload: passwords and fields in `exclude` are dropped by snapshot().
* `actor` is the acting User, or None for system actions.
* Bulk and queryset writes (`bulk_create`, `update()`) skip save(); record one
  event per batch yourself, with the affected ids and counts.

Example:

    with transaction.atomic():
        before = snapshot(item)
        item.name = "New"
        item.save()
        record_updated(actor=request.user, before=before, obj=item)
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Collection, Mapping
from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractBaseUser
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, models
from tenants.context import get_current_tenant
from tenants.exceptions import TenantMismatch

from . import payloads
from .context import _allow_platform_write, _allow_write, get_correlation_id
from .exceptions import AuditNotInTransaction, InvalidAuditEvent
from .models import AuditEvent, PlatformAuditEvent

# Matched with fullmatch(): `$` would also accept a trailing newline.
EVENT_TYPE_RE = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+")
CORRELATION_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,64}")
MAX_PAYLOAD_BYTES = 16 * 1024
MAX_PAYLOAD_DEPTH = 8
ALWAYS_EXCLUDED_FIELDS = frozenset({"password"})
_encoder = DjangoJSONEncoder()


def _validate_event_type(event_type: str) -> None:
    if not EVENT_TYPE_RE.fullmatch(event_type) or len(event_type) > 100:
        raise InvalidAuditEvent(f"event_type {event_type!r} must look like 'domain.verb'.")


def _require_atomic(name: str) -> None:
    if not connection.in_atomic_block:
        raise AuditNotInTransaction(
            f"{name} must run inside transaction.atomic(), together with the mutation."
        )


def _validate_actor(actor: AbstractBaseUser | None) -> None:
    if actor is not None and not (
        isinstance(actor, get_user_model()) and not actor._state.adding and actor.pk is not None
    ):
        raise InvalidAuditEvent(
            "actor must be a saved instance of the user model, or None for a system action."
        )


def _depth_exceeds(value: Any, limit: int, depth: int = 1) -> bool:
    """True when containers nest deeper than `limit` (stops early, never recurses far)."""
    if isinstance(value, Mapping):
        children: Any = value.values()
    elif isinstance(value, list | tuple):
        children = value
    else:
        return False
    if depth > limit:
        return True
    return any(_depth_exceeds(child, limit, depth + 1) for child in children)


def _json_payload(payload: Mapping[str, Any] | None) -> dict[str, Any]:
    data = dict(payload) if payload is not None else {}
    if _depth_exceeds(data, MAX_PAYLOAD_DEPTH):
        raise InvalidAuditEvent(f"payload is nested deeper than {MAX_PAYLOAD_DEPTH} levels.")
    try:
        encoded = _encoder.encode(data)
    except (TypeError, ValueError) as exc:
        raise InvalidAuditEvent(f"payload is not JSON-serialisable: {exc}") from exc
    if len(encoded.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise InvalidAuditEvent(f"payload is larger than {MAX_PAYLOAD_BYTES} bytes of JSON.")
    return data


def _resolve_correlation_id(correlation_id: str | None) -> str | None:
    cid = correlation_id if correlation_id is not None else get_correlation_id()
    if cid is not None and not CORRELATION_ID_RE.fullmatch(cid):
        raise InvalidAuditEvent("correlation_id must be 1-64 characters of [A-Za-z0-9._:-].")
    return cid


def record_event(
    *,
    event_type: str,
    actor: AbstractBaseUser | None,
    target: models.Model | None = None,
    payload: Mapping[str, Any] | None = None,
    correlation_id: str | None = None,
) -> AuditEvent:
    """Append one audit event for the current tenant. Raises on any problem."""
    _validate_event_type(event_type)
    _require_atomic("record_event()")
    _validate_actor(actor)
    data = _json_payload(payload)

    tenant = get_current_tenant()
    target_model = ""
    target_id = ""
    if target is not None:
        if target.pk is None:
            raise InvalidAuditEvent("target must be saved before its event is recorded.")
        owner = getattr(target, "tenant_id", None)
        if owner is not None and owner != tenant.pk:
            raise TenantMismatch(
                f"audit target {target._meta.label} belongs to tenant {owner}, "
                f"current tenant is {tenant.pk}"
            )
        target_model = target._meta.label
        target_id = str(target.pk)

    cid = _resolve_correlation_id(correlation_id)
    event = AuditEvent(
        actor_id=actor.pk if actor is not None else None,
        event_type=event_type,
        target_model=target_model,
        target_id=target_id,
        payload=data,
        correlation_id=cid or "",
    )
    with _allow_write():
        event.save()
    return event


# ---- platform events (no tenant) --------------------------------------------------------

# TRIPWIRE, not a guarantee. The platform log is irreversible, so the hard control is a
# per-event-type payload allowlist, required of the first caller (see audit/README.md).
# Keys are normalised (NFKC, casefold, non-alphanumerics dropped), so "Pass-Word" matches.
# Non-ASCII keys are refused outright (homoglyphs defeat any list).
SECRET_KEY_FRAGMENTS = (  # substring of the normalised key
    "password",
    "passwd",
    "passphrase",
    "secret",
    "token",
    "apikey",
    "accesskey",
    "signingkey",
    "encryptionkey",
    "privatekey",
    "authorization",
    "credential",
    "bearer",
    "cookie",
    "session",
    "databaseurl",
    "connectionstring",
    "mfaseed",
    "mfacode",
    "recoverycode",
    "totp",
)
SECRET_KEY_WHOLE = frozenset({"key", "hash", "seed", "salt", "pwd", "pin", "pass", "otp", "dsn"})
SECRET_KEY_TOKENS = frozenset({"pwd", "otp", "jwt", "dsn", "pin", "pass"})  # a word inside the key
SECRET_VALUE_PATTERNS = (
    ("a bearer/basic credential", re.compile(r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")),
    ("a JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*")),
    ("a private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("a URL with credentials", re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@")),
    ("a long hex string", re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{32,}(?![0-9A-Za-z])")),
    ("a long base64-like string", re.compile(r"[A-Za-z0-9+/_=-]{40,}")),
)
_KEY_OK = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


def _key_problem(key: Any) -> str | None:
    text = str(key)
    if not _KEY_OK.fullmatch(text):
        return "keys must be 1-64 ASCII characters of [A-Za-z0-9_.:-]"
    folded = unicodedata.normalize("NFKC", text).casefold()
    normalised = "".join(ch for ch in folded if ch.isalnum())
    tokens = {t for t in re.split(r"[^a-z0-9]+", folded) if t}
    if (
        normalised in SECRET_KEY_WHOLE
        or any(fragment in normalised for fragment in SECRET_KEY_FRAGMENTS)
        or tokens & SECRET_KEY_TOKENS
    ):
        return "key looks like a secret"
    return None


def _value_problem(value: str, depth: int = 0) -> str | None:
    for label, pattern in SECRET_VALUE_PATTERNS:
        if pattern.search(value):
            return f"value looks like {label}"
    stripped = value.strip()
    if depth < 2 and stripped[:1] in ("{", "["):
        try:
            inner = json.loads(stripped)
        except RecursionError as exc:
            raise InvalidAuditEvent("a string value is JSON nested too deeply to check.") from exc
        except ValueError:
            return None
        if _depth_exceeds(inner, MAX_PAYLOAD_DEPTH):
            raise InvalidAuditEvent("a string value is JSON nested too deeply to check.")
        found = _secret_problems(inner, "json-string", depth + 1)
        if found:
            return "string holds JSON with " + found[0].split(": ", 1)[1]
    return None


def _secret_problems(value: Any, path: str = "payload", depth: int = 0) -> list[str]:
    found: list[str] = []
    if isinstance(value, Mapping):
        for key, inner in value.items():
            where = f"{path}.{key}"
            problem = _key_problem(key)
            if problem:
                found.append(f"{where}: {problem}")
            found.extend(_secret_problems(inner, where, depth))
    elif isinstance(value, list | tuple):
        for index, inner in enumerate(value):
            found.extend(_secret_problems(inner, f"{path}[{index}]", depth))
    elif isinstance(value, str):
        problem = _value_problem(value, depth)
        if problem:
            found.append(f"{path}: {problem}")
    return found


def record_platform_event(
    *,
    event_type: str,
    actor: AbstractBaseUser | None,
    target: models.Model | None = None,
    payload: Mapping[str, Any] | None = None,
    correlation_id: str | None = None,
) -> PlatformAuditEvent:
    """Append one platform audit event (no tenant). Raises on any problem.

    CONTRACT (same as record_event, minus the tenant):

    * Call inside the SAME `transaction.atomic()` as the mutation it describes
      (AuditNotInTransaction otherwise). Never wrap in try/except, never write it "later".
    * Use it for events that belong to no tenant: tenant creation, password changes,
      superuser/staff flag changes, login of a user with no membership, bootstrap and
      other events outside a tenant context. Events inside a tenant use `record_event`.
      An event about one user's account that happens in a request already inside a tenant
      context is still a platform event: the account is not tenant-owned.
    * `event_type` is dotted lowercase, `<domain>.<verb>` (`tenant.created`).
    * `actor` is a saved user instance, or None for system actions.
    * `target` is any saved model instance (tenant-owned or not; no tenant check, there is
      no tenant to compare with). Its label and pk are stored.
    * `payload` is JSON-safe, at most MAX_PAYLOAD_BYTES of JSON and MAX_PAYLOAD_DEPTH levels
      deep (also enforced by record_event). The log is irreversible, so a secret written
      here stays in every backup. A TRIPWIRE refuses secret-looking keys (normalised; ASCII
      only) and secret-shaped string values (bearer/JWT/private key/URL credentials/long
      hex or base64). It is NOT a guarantee. The HARD control is the per-event-type payload
      allowlist in audit.payloads (S2-01): an unlisted event type, or a payload whose keys are
      not exactly the listed ones, is refused. Values are built server-side, never a request
      body or snapshot(user). Prefer ids over personal data: payloads can never be erased.
    * `correlation_id` is 1-64 characters of [A-Za-z0-9._:-]; defaults to the correlation
      scope.
    """
    _validate_event_type(event_type)
    _require_atomic("record_platform_event()")
    _validate_actor(actor)
    data = _json_payload(payload)
    payloads.enforce(event_type, data)
    try:
        problems = _secret_problems(data)
    except RecursionError as exc:  # safety net; depth is capped before this runs
        raise InvalidAuditEvent("payload is nested too deeply to check.") from exc
    if problems:
        raise InvalidAuditEvent("payload must not contain secrets: " + "; ".join(problems))
    target_model = ""
    target_id = ""
    if target is not None:
        if target.pk is None or target._state.adding:
            raise InvalidAuditEvent("target must be saved before its event is recorded.")
        target_model = target._meta.label
        target_id = str(target.pk)
    cid = _resolve_correlation_id(correlation_id)
    event = PlatformAuditEvent(
        actor_id=actor.pk if actor is not None else None,
        event_type=event_type,
        target_model=target_model,
        target_id=target_id,
        payload=data,
        correlation_id=cid or "",
    )
    with _allow_platform_write():
        event.save()
    return event


# ---- diff helpers -------------------------------------------------------------


def snapshot(obj: models.Model, exclude: Collection[str] = ()) -> dict[str, Any]:
    """Field values of a model instance as JSON-safe data, minus secrets.

    Keys are attnames (`widget_id`). `password` and anything in `exclude` is dropped.
    """
    skip = ALWAYS_EXCLUDED_FIELDS | set(exclude)
    result: dict[str, Any] = {}
    for field in obj._meta.concrete_fields:
        if field.name in skip or field.attname in skip:
            continue
        result[field.attname] = json.loads(
            json.dumps(getattr(obj, field.attname), cls=DjangoJSONEncoder)
        )
    return result


def diff_snapshots(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, dict[str, Any]]:
    """{field: {"old": ..., "new": ...}} for every key whose value differs."""
    keys = sorted(set(before) | set(after))
    return {
        k: {"old": before.get(k), "new": after.get(k)}
        for k in keys
        if before.get(k) != after.get(k)
    }


def record_created(
    *, actor: AbstractBaseUser | None, obj: models.Model, exclude: Collection[str] = ()
) -> AuditEvent:
    return record_event(
        event_type=f"{obj._meta.model_name}.created",
        actor=actor,
        target=obj,
        payload={"after": snapshot(obj, exclude)},
    )


def record_updated(
    *,
    actor: AbstractBaseUser | None,
    before: Mapping[str, Any],
    obj: models.Model,
    exclude: Collection[str] = (),
) -> AuditEvent:
    """`before` comes from snapshot(obj) taken before the change (same `exclude`)."""
    return record_event(
        event_type=f"{obj._meta.model_name}.updated",
        actor=actor,
        target=obj,
        payload={"changes": diff_snapshots(before, snapshot(obj, exclude))},
    )


def record_deleted(
    *, actor: AbstractBaseUser | None, obj: models.Model, exclude: Collection[str] = ()
) -> AuditEvent:
    """Call BEFORE obj.delete() (Django clears the pk afterwards), in the same atomic block."""
    return record_event(
        event_type=f"{obj._meta.model_name}.deleted",
        actor=actor,
        target=obj,
        payload={"before": snapshot(obj, exclude)},
    )
