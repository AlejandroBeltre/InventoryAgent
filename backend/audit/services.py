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
from collections.abc import Collection, Mapping
from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractBaseUser
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, models
from tenants.context import get_current_tenant
from tenants.exceptions import TenantMismatch

from .context import _allow_platform_write, _allow_write, get_correlation_id
from .exceptions import AuditNotInTransaction, InvalidAuditEvent
from .models import AuditEvent, PlatformAuditEvent

EVENT_TYPE_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
CORRELATION_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
ALWAYS_EXCLUDED_FIELDS = frozenset({"password"})
_encoder = DjangoJSONEncoder()


def _validate_event_type(event_type: str) -> None:
    if not EVENT_TYPE_RE.match(event_type) or len(event_type) > 100:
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


def _json_payload(payload: Mapping[str, Any] | None) -> dict[str, Any]:
    data = dict(payload) if payload is not None else {}
    try:
        _encoder.encode(data)
    except (TypeError, ValueError) as exc:
        raise InvalidAuditEvent(f"payload is not JSON-serialisable: {exc}") from exc
    return data


def _resolve_correlation_id(correlation_id: str | None) -> str | None:
    cid = correlation_id if correlation_id is not None else get_correlation_id()
    if cid is not None and not CORRELATION_ID_RE.match(cid):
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

# Payload keys that look like secrets are refused (case-insensitive substring, any depth).
# A tripwire, not a proof: it cannot recognise a secret stored under an innocent key.
SECRET_KEY_FRAGMENTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "credential",
    "private_key",
    "otp",
    "totp",
    "mfa_code",
    "recovery_code",
    "session_key",
)


def _secret_keys(value: Any, path: str = "payload") -> list[str]:
    found: list[str] = []
    if isinstance(value, Mapping):
        for key, inner in value.items():
            where = f"{path}.{key}"
            if any(fragment in str(key).lower() for fragment in SECRET_KEY_FRAGMENTS):
                found.append(where)
            found.extend(_secret_keys(inner, where))
    elif isinstance(value, list | tuple):
        for index, inner in enumerate(value):
            found.extend(_secret_keys(inner, f"{path}[{index}]"))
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
    * `payload` is JSON-safe and holds no secrets: keys that look like secrets (password,
      token, secret, otp, ...) are refused with InvalidAuditEvent.
    * `correlation_id` is 1-64 characters of [A-Za-z0-9._:-]; defaults to the correlation
      scope.
    """
    _validate_event_type(event_type)
    _require_atomic("record_platform_event()")
    _validate_actor(actor)
    data = _json_payload(payload)
    secrets_found = _secret_keys(data)
    if secrets_found:
        raise InvalidAuditEvent(
            "payload must not contain secrets; refused keys: " + ", ".join(secrets_found)
        )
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
