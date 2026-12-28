"""Support-only deletion and restore of client records (S2-22, FR-A5, NFR-4).

Owner policy (2026-12-21): users never delete. A client who needs a record removed asks support,
and an operator runs `manage.py support_record`, which calls this module. There is no HTTP route.
See docs/runbooks/support-deletion.md for the procedure around it.

* One call is one transaction for one tenant and one kind of record: all ids or none.
* A dry run executes every check and rolls back. Nothing is written unless `apply` is true.
* Every record gets its own audit event in the tenant's log (`sale.deleted`, `sale.restored`)
  with the reason, the ticket, the operator and, for a deletion, all the values it had. The
  events of one run share a correlation id.
* `operator` is DECLARED, not authenticated: there are no support accounts yet, so the event has
  no actor and says so under `declared_operator`. The control is who can open a shell on the
  server.
* A record that live records use is refused, never cascaded.

Locks: the records themselves, in id order, with the full row lock. It conflicts with the key-share
lock a new child row takes on its parent, so a child is either seen by the usage check or refused
by the database trigger (catalog/migrations/_soft_delete.py). See accounts/locking.py.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import uuid4

from audit.services import record_event, snapshot
from catalog.models import Item, Supplier, SupplierPart
from django.db import IntegrityError, transaction
from django.db.models.fields.reverse_related import ForeignObjectRel
from django.utils import timezone
from forecasts.models import Backtest, Forecast
from history.models import Purchase, Sale, StockAdjustment, StockoutPeriod, StockRecord
from proposals.models import ItemPlan
from tenants.context import tenant_context
from tenants.models import Tenant
from tenants.soft_delete import SoftDeletableModel

RECORD_MODELS: dict[str, type[SoftDeletableModel]] = {
    str(model._meta.model_name): model
    for model in (
        Item,
        Supplier,
        SupplierPart,
        Sale,
        Purchase,
        StockRecord,
        StockAdjustment,
        StockoutPeriod,
        Forecast,
        Backtest,
        ItemPlan,
    )
}
MAX_RECORDS = 100
MAX_LISTED = 200
MIN_REASON = 10
MAX_REASON = 500
MAX_LABEL = 100
# `inputs` is the long weekly series of a forecast or backtest, and `results` the numbers of every
# model in a backtest. They would not fit in an audit event, and the row keeps them: the database
# refuses to change it.
_SNAPSHOT_EXCLUDE = ("tenant", "deleted_at", "inputs", "results")


class SupportRefused(Exception):
    """The request was refused and nothing was written. `code` is stable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class RecordView:
    pk: int
    values: dict[str, Any]
    deleted_at: datetime | None


@dataclass(frozen=True)
class SupportReport:
    tenant_slug: str
    tenant_name: str
    kind: str
    applied: bool
    correlation_id: str
    records: tuple[RecordView, ...]


@dataclass(frozen=True)
class _Request:
    tenant: Tenant
    model: type[SoftDeletableModel]
    kind: str
    ids: list[int]
    evidence: dict[str, str]
    apply: bool
    correlation_id: str


def delete_records(
    *,
    tenant_slug: str,
    kind: str,
    ids: Sequence[int],
    reason: str,
    ticket: str,
    operator: str,
    apply: bool = False,
) -> SupportReport:
    """Mark records deleted. Raises SupportRefused; then nothing was written."""
    request = _request(tenant_slug, kind, ids, reason, ticket, operator, apply)
    with tenant_context(request.tenant), transaction.atomic():
        rows = _locked(request, deleted=False)
        _refuse_if_used(request)
        now = timezone.now()
        _mark(request, now)
        records = []
        for row in rows:
            values = snapshot(row, _SNAPSHOT_EXCLUDE)
            _record(request, row, "deleted", {"before": values})
            records.append(RecordView(row.pk, values, now))
        return _finish(request, records)


def restore_records(
    *,
    tenant_slug: str,
    kind: str,
    ids: Sequence[int],
    reason: str,
    ticket: str,
    operator: str,
    apply: bool = False,
) -> SupportReport:
    """Bring deleted records back exactly as they were. Raises SupportRefused."""
    request = _request(tenant_slug, kind, ids, reason, ticket, operator, apply)
    with tenant_context(request.tenant), transaction.atomic():
        rows = _locked(request, deleted=True)
        _refuse_if_parent_deleted(request, rows)
        try:
            with transaction.atomic():
                _mark(request, None)
        except IntegrityError as exc:
            raise SupportRefused(
                "conflict",
                "A live record now uses the same unique values (SKU, name, item and date), or a "
                f"record it points at was just deleted: {str(exc).splitlines()[0]}",
            ) from exc
        records = []
        for row in rows:
            values = snapshot(row, _SNAPSHOT_EXCLUDE)
            was = row.deleted_at
            _record(request, row, "restored", {"after": values, "deleted_at": was})
            records.append(RecordView(row.pk, values, None))
        return _finish(request, records)


def list_deleted(*, tenant_slug: str, kind: str) -> SupportReport:
    """The most recently deleted records of one kind (at most MAX_LISTED). Read only."""
    tenant, model = _tenant(tenant_slug), _model(kind)
    with tenant_context(tenant):
        rows = model.objects.with_deleted().filter(deleted_at__isnull=False)
        records = tuple(
            RecordView(row.pk, snapshot(row, _SNAPSHOT_EXCLUDE), row.deleted_at)
            for row in rows.order_by("-deleted_at", "-pk")[:MAX_LISTED]
        )
    return SupportReport(tenant.slug, tenant.name, kind, False, "", records)


# ---- steps ----------------------------------------------------------------------------------


def _locked(request: _Request, *, deleted: bool) -> list[SoftDeletableModel]:
    """The requested rows, locked. Refuses unless every id is there in the expected state."""
    every = request.model.objects.with_deleted().filter(pk__in=request.ids)
    rows = list(every.select_for_update(of=("self",)).order_by("pk"))
    missing = sorted(set(request.ids) - {row.pk for row in rows})
    if missing:
        raise SupportRefused(
            "not_found",
            f"Tenant {request.tenant.slug!r} has no {request.kind} with id {_ids(missing)}.",
        )
    wrong = [row.pk for row in rows if (row.deleted_at is not None) != deleted]
    if wrong:
        if deleted:
            raise SupportRefused("not_deleted", f"Not deleted: {request.kind} {_ids(wrong)}.")
        raise SupportRefused("already_deleted", f"Already deleted: {request.kind} {_ids(wrong)}.")
    return rows


def _refuse_if_used(request: _Request) -> None:
    """Every foreign key to this model counts, hidden ones (related_name="+") included, so a
    future model is covered without a change here."""
    used = []
    for relation in request.model._meta.get_fields(include_hidden=True):
        if not isinstance(relation, ForeignObjectRel) or relation.many_to_many:
            continue
        child: Any = relation.related_model
        count = child._default_manager.filter(**{f"{relation.field.name}__in": request.ids}).count()
        if count:
            used.append(f"{count} {child._meta.model_name}")
    if used:
        raise SupportRefused(
            "in_use",
            f"Live records still use it: {', '.join(used)}. Delete those first, or deactivate "
            "the record instead.",
        )


def _refuse_if_parent_deleted(request: _Request, rows: list[SoftDeletableModel]) -> None:
    for field in request.model._meta.concrete_fields:
        parent: Any = field.related_model
        if not (isinstance(parent, type) and issubclass(parent, SoftDeletableModel)):
            continue
        wanted = {getattr(row, field.attname) for row in rows} - {None}
        live = set(parent.objects.filter(pk__in=wanted).values_list("pk", flat=True))
        if wanted - live:
            raise SupportRefused(
                "parent_deleted",
                f"Restore first: {parent._meta.model_name} {_ids(sorted(wanted - live))}.",
            )


def _mark(request: _Request, value: datetime | None) -> None:
    rows = request.model.objects.with_deleted().filter(pk__in=request.ids)
    changed = rows.update(deleted_at=value)
    if changed != len(request.ids):
        raise RuntimeError(f"Expected to mark {len(request.ids)} rows, marked {changed}.")


def _record(request: _Request, row: SoftDeletableModel, verb: str, facts: dict[str, Any]) -> None:
    record_event(
        event_type=f"{request.kind}.{verb}",
        actor=None,
        target=row,
        payload={**facts, **request.evidence},
        correlation_id=request.correlation_id,
    )


def _finish(request: _Request, records: list[RecordView]) -> SupportReport:
    if not request.apply:
        transaction.set_rollback(True)
    return SupportReport(
        request.tenant.slug,
        request.tenant.name,
        request.kind,
        request.apply,
        request.correlation_id if request.apply else "",
        tuple(records),
    )


# ---- input ----------------------------------------------------------------------------------


def _request(
    tenant_slug: str,
    kind: str,
    ids: Sequence[int],
    reason: str,
    ticket: str,
    operator: str,
    apply: bool,
) -> _Request:
    unique = sorted(set(ids))
    if not unique or len(unique) > MAX_RECORDS:
        raise SupportRefused("invalid_ids", f"Give between 1 and {MAX_RECORDS} ids.")
    evidence = {
        "reason": _text("reason", reason, MIN_REASON, MAX_REASON),
        "ticket": _text("ticket", ticket, 1, MAX_LABEL),
        "declared_operator": _text("operator", operator, 3, MAX_LABEL),
    }
    correlation_id = f"support-{uuid4().hex}"
    return _Request(
        _tenant(tenant_slug), _model(kind), kind, unique, evidence, apply, correlation_id
    )


def _tenant(slug: str) -> Tenant:
    """By slug only: an id is too easy to mistype. An inactive tenant is allowed, because a
    client that has left may still ask for a removal."""
    tenant = Tenant.objects.filter(slug=slug).first()
    if tenant is None:
        raise SupportRefused("tenant_not_found", f"No tenant with slug {slug!r}.")
    return tenant


def _model(kind: str) -> type[SoftDeletableModel]:
    if kind not in RECORD_MODELS:
        raise SupportRefused("unknown_kind", f"Use one of: {', '.join(RECORD_MODELS)}.")
    return RECORD_MODELS[kind]


def _text(name: str, value: str, minimum: int, maximum: int) -> str:
    if value != value.strip() or not minimum <= len(value) <= maximum:
        raise SupportRefused(
            f"invalid_{name}",
            f"The {name} needs {minimum} to {maximum} characters, without spaces around it.",
        )
    if any(unicodedata.category(ch) in ("Cc", "Cf", "Cs") for ch in value):
        raise SupportRefused(f"invalid_{name}", f"The {name} has control or invisible characters.")
    return value


def _ids(ids: Sequence[int]) -> str:
    return ", ".join(map(str, ids))
