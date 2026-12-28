"""Approve or reject a proposal: who may, and what must be true at that moment (FR-F2, FR-F5).

`approve_proposal` and `reject_proposal` are what the endpoints call, and nothing else approves or
rejects. Each does everything in one transaction, under these locks (order: accounts/locking.py):

    membership of the person, tenant (to approve only), proposal

and then checks, in this order:

1. a fresh MFA proof and the approver role, both read again: the request may have waited;
2. the proposal waits for a decision and its time has not passed (FR-F6);
3. the person neither created nor edited it. A trigger refuses those too;
4. its contents are the ones the person saw (FR-F3);
5. to approve: its risk outcomes are the ones the person saw, and still the same when every check is
   run again now. A stored outcome gets old: purchases are recorded, other orders are approved, a
   month ends, a limit is lowered. The tenant lock keeps other approvals, edits and generations out,
   and each of two orders that wait counts the other (risk.py), so two approvals cannot pass one cap
   together. When the outcome differs, it is stored as a new revision of the proposal and the
   approval is refused, so that the person decides on what is true now;
6. to approve: the order is not high risk.

HIGH RISK (FR-F4): nobody can approve such an order yet, with the elevated permission or without it.
S5-07 adds that path, with its written justification. Rejecting one is allowed.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from enum import StrEnum
from typing import Any

from accounts.models import Membership
from accounts.roles import Action, Role, role_allows
from django.db import OperationalError, connection, transaction
from django.utils import timezone
from tenants.context import get_current_tenant
from tenants.models import Tenant

from engine.risk import RiskSeverity

from .approvals import ProposalChanged, approve
from .contents import content_hash
from .models import REASON_LENGTH, Proposal, ProposalEdit, Rejection, State
from .risk import recheck_proposal, risk_severity, with_risk
from .states import IllegalTransition, ProposalExpired, change_state

LOCK_TIMEOUT = "5s"  # a generation holds the tenant for as long as it takes
_LOCK_NOT_AVAILABLE = "55P03"


class Refusal(StrEnum):
    """Why somebody may not decide on a proposal. The API uses the values as error codes."""

    DECIDED = "proposal_not_waiting"
    EXPIRED = "proposal_expired"
    CREATOR = "creator"
    EDITOR = "editor"
    ROLE = "role"
    HIGH_RISK = "high_risk"


REFUSALS = [reason.value for reason in Refusal]


class Refused(Exception):
    def __init__(self, reason: Refusal) -> None:
        super().__init__(reason.value)
        self.reason = reason


class RiskChanged(Exception):
    """The risk checks have another outcome than the one the person saw. The new one is stored."""


class Busy(Exception):
    """Another change of the tenant's proposals took too long. Nothing was changed."""


def refusal(
    proposal: Proposal, membership: Membership | None, *, severity: RiskSeverity | None = None
) -> Refusal | None:
    """The first reason why this person cannot decide on the proposal, or None.

    `severity` is that of the proposal when the decision is to approve, and None to reject.
    """
    if proposal.state == State.EXPIRED:
        return Refusal.EXPIRED
    if proposal.state != State.PROPOSED:
        return Refusal.DECIDED
    if proposal.is_overdue():
        return Refusal.EXPIRED
    if membership is not None:
        if proposal.created_by_id == membership.user_id:
            return Refusal.CREATOR
        if ProposalEdit.objects.filter(proposal=proposal, edited_by=membership.user_id).exists():
            return Refusal.EDITOR
    if membership is None or not role_allows(Role(membership.role), Action.APPROVE_PO):
        return Refusal.ROLE
    return Refusal.HIGH_RISK if severity is RiskSeverity.HIGH else None


def approve_proposal(
    proposal_id: int,
    *,
    actor: Any,
    check_mfa: Callable[[], None],
    reason: str,
    seen_hash: str,
    seen_revision: int,
) -> None:
    """Approve the contents and the risk outcomes that the person saw, or nothing.

    `check_mfa` raises unless the login has a fresh MFA proof. Raises Refused, ProposalChanged,
    RiskChanged, Busy, Proposal.DoesNotExist, or ValueError for a bad reason.
    """
    with _decision():
        membership = _lock_person(actor, check_mfa)
        Tenant.objects.select_for_update(no_key=True).get(pk=get_current_tenant().pk)
        proposal = _lock_proposal(proposal_id, membership, seen_hash)
        risk_changed = proposal.revision != seen_revision or recheck_proposal(proposal, actor)
        if not risk_changed:
            severity = risk_severity(with_risk(Proposal.objects.all()).get(pk=proposal_id))
            if reason_against := refusal(proposal, membership, severity=severity):
                raise Refused(reason_against)
            approve(
                proposal_id,
                actor=actor,
                reason=reason,
                seen_hash=seen_hash,
                details={
                    "revision": proposal.revision,
                    "risk_severity": severity.value if severity else None,
                },
            )
    # Only now, so that the new outcomes are committed.
    if risk_changed:
        raise RiskChanged(f"the risk checks of proposal {proposal_id} have another outcome")


def reject_proposal(
    proposal_id: int, *, actor: Any, check_mfa: Callable[[], None], reason: str, seen_hash: str
) -> None:
    """Reject the contents that the person saw. Raises as `approve_proposal`, not RiskChanged."""
    reason = reason.strip()
    if not 0 < len(reason) <= REASON_LENGTH:
        raise ValueError(f"a rejection needs a reason of at most {REASON_LENGTH} characters")
    with _decision():
        membership = _lock_person(actor, check_mfa)
        proposal = _lock_proposal(proposal_id, membership, seen_hash)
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


@contextmanager
def _decision() -> Iterator[None]:
    """One transaction that does not wait for ever, with the refusals of the states in ours."""
    try:
        with transaction.atomic():
            if connection.vendor == "postgresql":
                with connection.cursor() as cursor:
                    cursor.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
            yield
    except OperationalError as exc:
        if getattr(exc.__cause__, "sqlstate", None) != _LOCK_NOT_AVAILABLE:
            raise
        raise Busy("the proposals of the tenant are locked") from exc
    except ProposalExpired as exc:  # its time passed after our own check
        raise Refused(Refusal.EXPIRED) from exc
    except IllegalTransition as exc:
        expired = exc.current is State.EXPIRED
        raise Refused(Refusal.EXPIRED if expired else Refusal.DECIDED) from exc


def _lock_person(actor: Any, check_mfa: Callable[[], None]) -> Membership | None:
    membership = (
        Membership.objects.select_for_update(no_key=True)
        .filter(user_id=actor.pk, tenant=get_current_tenant(), is_active=True)
        .first()
    )
    check_mfa()
    return membership


def _lock_proposal(proposal_id: int, membership: Membership | None, seen_hash: str) -> Proposal:
    proposal: Proposal = Proposal.objects.select_for_update(no_key=True).get(pk=proposal_id)
    if reason_against := refusal(proposal, membership):
        raise Refused(reason_against)
    if seen_hash != content_hash(proposal_id):
        raise ProposalChanged(f"proposal {proposal_id} changed after it was read")
    return proposal
