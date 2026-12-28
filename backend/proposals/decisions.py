"""Approve, reject or cancel a proposal: who may, and what must be true then (FR-F2, FR-F5).

`approve_proposal`, `reject_proposal` and `cancel_proposal` are what the endpoints call, and nothing
else approves or rejects, or cancels what was approved. Each does everything in one transaction,
under these locks (order: accounts/locking.py):

    role of the person, tenant (not to reject), proposal,
    then its supplier parts, items and supplier (to approve only)

To approve or reject, it then checks, in this order:

1. a fresh MFA proof and the approver role, both read again: the request may have waited;
2. the proposal waits for a decision and its time has not passed (FR-F6);
3. the person neither created nor edited it. A trigger refuses those too;
4. its contents are the ones the person saw (FR-F3);
5. to approve: its supplier, items and supplier parts are still active. One that was deactivated
   after the order was proposed stops the approval, as it stops a new purchase;
6. to approve: its risk outcomes are the ones the person saw, and still the same when every check is
   run again now. A stored outcome gets old: purchases are recorded, other orders are approved, a
   month ends, a limit is lowered. The tenant lock keeps other approvals, edits and generations out,
   and each of two orders that wait counts the other (risk.py), so two approvals cannot pass one cap
   together. When the outcome differs, it is stored as a new revision of the proposal and the
   approval is refused, so that the person decides on what is true now;
7. to approve a high-risk order: the person has the permission for those, and writes a justification
   in place of the reason (FR-F4). An order is high risk with any check of severity HIGH (FR-E3), a
   check that failed included. Rejecting one needs neither.

The risk that counts is the one at the moment of the approval. An order whose high risk is gone by
then takes the normal path, after the person has seen the new outcome. The owner has not confirmed
that default. The earlier outcome stays stored under its revision.

CANCELLING (S5-14, owner decisions 2026-12-28) is for a proposal that is approved or ordered. A
buyer or an admin may do it, also the one who created it, with a fresh MFA proof and a reason. The
state and the contents must be the ones the person saw: cancelling an order that was placed
meanwhile is another decision. Nothing else about the order matters, so one that is high risk or has
something deactivated can be cancelled. Its approval becomes void and it is final. The tenant lock
keeps generations and approvals out, which count the order as on its way or as spent.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from enum import StrEnum
from typing import Any

from accounts.permissions import lock_allowed_actions
from accounts.roles import Action
from catalog.models import Item, Supplier, SupplierPart
from catalog.services import InactiveReference, lock_active_rows
from django.db import OperationalError, transaction
from django.db.models import Q
from django.utils import timezone
from tenants.context import get_current_tenant
from tenants.models import Tenant

from core.lock_timeout import is_lock_timeout, set_lock_timeout
from engine.risk import RiskSeverity

from .approvals import ProposalChanged, approve
from .contents import content_hash
from .models import (
    REASON_LENGTH,
    WITH_APPROVAL,
    Cancellation,
    Proposal,
    ProposalEdit,
    Rejection,
    State,
)
from .risk import recheck_proposal, risk_severity, with_risk
from .states import IllegalTransition, ProposalExpired, change_state

LOCK_TIMEOUT = 5000  # milliseconds: a generation holds the tenant for as long as it takes


class Refusal(StrEnum):
    """Why somebody may not decide on a proposal. The API uses the values as error codes."""

    DECIDED = "proposal_not_waiting"
    EXPIRED = "proposal_expired"
    CREATOR = "creator"
    EDITOR = "editor"
    ROLE = "role"
    INACTIVE = "proposal_inactive"
    HIGH_RISK = "high_risk"


REFUSALS = [reason.value for reason in Refusal]


class CancelRefusal(StrEnum):
    """Why somebody may not cancel a proposal. The API uses the values as error codes."""

    NOT_APPROVED = "proposal_not_approved"
    ROLE = "role"


CANCEL_REFUSALS = [reason.value for reason in CancelRefusal]


class Refused(Exception):
    def __init__(self, reason: Refusal | CancelRefusal) -> None:
        super().__init__(reason.value)
        self.reason = reason


class RiskChanged(Exception):
    """The risk checks have another outcome than the one the person saw. The new one is stored."""


class Busy(Exception):
    """Another change of the tenant's proposals took too long. Nothing was changed."""


def refusal(proposal: Proposal, user_id: int, actions: frozenset[Action]) -> Refusal | None:
    """The first reason why a person who may do these actions cannot decide on it, or None."""
    if proposal.state == State.EXPIRED:
        return Refusal.EXPIRED
    if proposal.state != State.PROPOSED:
        return Refusal.DECIDED
    if proposal.is_overdue():
        return Refusal.EXPIRED
    if proposal.created_by_id == user_id:
        return Refusal.CREATOR
    if ProposalEdit.objects.filter(proposal=proposal, edited_by=user_id).exists():
        return Refusal.EDITOR
    if Action.APPROVE_PO not in actions:
        return Refusal.ROLE
    return None


def approval_refusal(
    proposal: Proposal, severity: RiskSeverity | None, actions: frozenset[Action]
) -> Refusal | None:
    """Why a person who may do these actions cannot approve it as it is now, or None. They can still
    reject it."""
    inactive_line = Q(item__is_active=False) | Q(supplier_part__is_active=False)
    if (
        not proposal.supplier.is_active
        or proposal.lines.filter(inactive_line, removed_at__isnull=True).exists()
    ):
        return Refusal.INACTIVE
    if severity is RiskSeverity.HIGH and Action.APPROVE_RISKY_PO not in actions:
        return Refusal.HIGH_RISK
    return None


def cancel_refusal(proposal: Proposal, actions: frozenset[Action]) -> CancelRefusal | None:
    """The first reason why a person who may do these actions cannot cancel it, or None."""
    if proposal.state not in WITH_APPROVAL:
        return CancelRefusal.NOT_APPROVED
    if Action.CANCEL_PO not in actions:
        return CancelRefusal.ROLE
    return None


def approve_proposal(
    proposal_id: int,
    *,
    actor: Any,
    check_mfa: Callable[[], None],
    seen_hash: str,
    seen_revision: int,
    reason: str = "",
    justification: str = "",
) -> None:
    """Approve the contents and the risk outcomes that the person saw, or nothing.

    A high-risk order takes a `justification`, any other a `reason`, never both. `check_mfa` raises
    unless the login has a fresh MFA proof. Raises Refused, ProposalChanged, RiskChanged, Busy,
    WrongText, Proposal.DoesNotExist, or ValueError for a text that is too long.
    """
    with _decision():
        actions = lock_allowed_actions(actor)
        Tenant.objects.select_for_update(no_key=True).get(pk=get_current_tenant().pk)
        proposal = _lock_proposal(proposal_id, actor, actions, check_mfa, seen_hash)
        _lock_references(proposal)
        check_mfa()  # again: that may have waited too
        risk_changed = proposal.revision != seen_revision or recheck_proposal(proposal, actor)
        if not risk_changed:
            severity = risk_severity(with_risk(Proposal.objects.all()).get(pk=proposal_id))
            if reason_against := approval_refusal(proposal, severity, actions):
                raise Refused(reason_against)
            approve(
                proposal_id,
                actor=actor,
                seen_hash=seen_hash,
                reason=reason,
                justification=justification,
            )
    # Only now, so that the new outcomes are committed.
    if risk_changed:
        raise RiskChanged(f"the risk checks of proposal {proposal_id} have another outcome")


def reject_proposal(
    proposal_id: int, *, actor: Any, check_mfa: Callable[[], None], reason: str, seen_hash: str
) -> None:
    """Reject the contents that the person saw. Raises as `approve_proposal`, not RiskChanged."""
    reason = _checked_reason(reason)
    with _decision():
        actions = lock_allowed_actions(actor)
        proposal = _lock_proposal(proposal_id, actor, actions, check_mfa, seen_hash)
        rejection = Rejection.objects.create(
            proposal=proposal,
            content_hash=seen_hash,
            rejected_by=actor,
            rejected_at=timezone.now(),
            reason=reason,
        )
        change_state(
            proposal_id,
            State.REJECTED,
            actor=actor,
            details={"reason": reason, "rejection": rejection.pk, "content_hash": seen_hash},
        )


def cancel_proposal(
    proposal_id: int,
    *,
    actor: Any,
    check_mfa: Callable[[], None],
    reason: str,
    seen_hash: str,
    seen_state: str,
) -> None:
    """Cancel the approved or ordered proposal that the person saw. Raises as `reject_proposal`."""
    reason = _checked_reason(reason)
    with _decision(moved=CancelRefusal.NOT_APPROVED):
        actions = lock_allowed_actions(actor)
        Tenant.objects.select_for_update(no_key=True).get(pk=get_current_tenant().pk)
        proposal: Proposal = Proposal.objects.select_for_update(no_key=True).get(pk=proposal_id)
        check_mfa()  # after the wait for the locks
        if reason_against := cancel_refusal(proposal, actions):
            raise Refused(reason_against)
        if seen_state != proposal.state or seen_hash != content_hash(proposal_id):
            raise ProposalChanged(f"proposal {proposal_id} changed after it was read")
        cancellation = Cancellation.objects.create(
            proposal=proposal,
            cancelled_from=proposal.state,
            content_hash=seen_hash,
            cancelled_by=actor,
            cancelled_at=timezone.now(),
            reason=reason,
        )
        change_state(
            proposal_id,
            State.CANCELLED,
            actor=actor,
            details={"reason": reason, "cancellation": cancellation.pk, "content_hash": seen_hash},
        )


def _checked_reason(reason: str) -> str:
    reason = reason.strip()
    if not 0 < len(reason) <= REASON_LENGTH:
        raise ValueError(f"a decision needs a reason of at most {REASON_LENGTH} characters")
    return reason


@contextmanager
def _decision(moved: Refusal | CancelRefusal = Refusal.DECIDED) -> Iterator[None]:
    """One transaction that does not wait for ever, with the refusals of the states in ours.
    `moved` is the one for a proposal in a state that this decision is not for."""
    try:
        with transaction.atomic():
            set_lock_timeout(LOCK_TIMEOUT)
            yield
    except OperationalError as exc:
        if not is_lock_timeout(exc):
            raise
        raise Busy("the proposals of the tenant are locked") from exc
    except ProposalExpired as exc:  # its time passed after our own check
        raise Refused(Refusal.EXPIRED) from exc
    except IllegalTransition as exc:
        late = moved is Refusal.DECIDED and exc.current is State.EXPIRED
        raise Refused(Refusal.EXPIRED if late else moved) from exc


def _lock_proposal(
    proposal_id: int,
    actor: Any,
    actions: frozenset[Action],
    check_mfa: Callable[[], None],
    seen_hash: str,
) -> Proposal:
    proposal: Proposal = Proposal.objects.select_for_update(no_key=True).get(pk=proposal_id)
    check_mfa()  # after the wait for the locks
    if reason_against := refusal(proposal, actor.pk, actions):
        raise Refused(reason_against)
    if seen_hash != content_hash(proposal_id):
        raise ProposalChanged(f"proposal {proposal_id} changed after it was read")
    return proposal


def _lock_references(proposal: Proposal) -> None:
    """A deactivation of what is ordered either is seen here or waits for the approval."""
    lines = list(proposal.lines.filter(removed_at__isnull=True))
    try:
        lock_active_rows(SupplierPart, {line.supplier_part_id for line in lines})
        lock_active_rows(Item, {line.item_id for line in lines})
        lock_active_rows(Supplier, {proposal.supplier_id})
    except InactiveReference as exc:
        raise Refused(Refusal.INACTIVE) from exc
