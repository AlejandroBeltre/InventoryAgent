"""The states of a proposal and the only way to change them (FR-F1).

    proposed  -> approved, rejected, expired, cancelled
    approved  -> ordered, cancelled by a person, or proposed again when a change of its contents
                 voids the approval (FR-F3)
    ordered   -> cancelled by a person

A person cancels an approved or ordered one with a reason (S5-14, owner decision 2026-12-28), so
that an order that is never placed or never delivered does not count as on order for ever. The
database asks for its Cancellation record.

Rejected, expired and cancelled are final. `change_state` refuses every other pair with
IllegalTransition, and records an audit event with every change. The model refuses to write `state`
in any other way, and a database trigger refuses the same pairs again, whoever writes.

Approving needs an Approval of the contents as they are now, and marking as ordered needs it to
match still (FR-F3). Leaving `approved` in any other way marks that approval void.

A proposal expires at its `expires_at` (FR-F6). From then on `change_state` refuses to approve it
with ProposalExpired, whether or not the job of expiry.py has run, and the database refuses it too.

`change_state` knows which moves exist, not who may make them. The rules of an approval (another
person, fresh MFA) belong to decisions.py, so nothing may pass APPROVED here except approvals.py,
and nothing REJECTED except decisions.py, which also cancels what was approved.
tests/test_proposal_states.py lists every caller.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from audit.services import record_event
from django.db import IntegrityError, transaction
from django.utils import timezone

from .contents import content_hash
from .models import WITH_APPROVAL, Approval, Proposal, ProposalRun, State

TRANSITIONS: Mapping[State, frozenset[State]] = {
    State.PROPOSED: frozenset({State.APPROVED, State.REJECTED, State.EXPIRED, State.CANCELLED}),
    State.APPROVED: frozenset({State.ORDERED, State.CANCELLED, State.PROPOSED}),
    State.REJECTED: frozenset(),
    State.EXPIRED: frozenset(),
    State.CANCELLED: frozenset(),
    State.ORDERED: frozenset({State.CANCELLED}),
}

# The refusal of the database (migration 0005), whose clock can be ahead of ours.
_LATE = "an expired proposal cannot be approved"

_EVENTS = {
    State.PROPOSED: "proposal.approval_voided",
    State.APPROVED: "proposal.approved",
    State.REJECTED: "proposal.rejected",
    State.EXPIRED: "proposal.expired",
    State.CANCELLED: "proposal.cancelled",
    State.ORDERED: "proposal.ordered",
}


class IllegalTransition(Exception):
    """The proposal cannot go from its state to the one asked for."""

    def __init__(self, proposal_id: int, current: State, wanted: State) -> None:
        super().__init__(f"proposal {proposal_id} cannot go from {current} to {wanted}")
        self.proposal_id = proposal_id
        self.current = current
        self.wanted = wanted


class ApprovalMismatch(Exception):
    """The proposal has no valid approval, or its contents are not the ones that were approved."""


class ProposalExpired(Exception):
    """The time to approve the proposal has passed. It may still be in the state proposed."""

    def __init__(self, proposal_id: int, expires_at: datetime) -> None:
        super().__init__(f"proposal {proposal_id} expired at {expires_at.isoformat()}")
        self.proposal_id = proposal_id
        self.expires_at = expires_at


def change_state(
    proposal_id: int,
    to: State,
    *,
    actor: Any,
    details: Mapping[str, Any] | None = None,
    replaced_by: ProposalRun | None = None,
) -> Proposal:
    """Move a proposal of the current tenant to `to` and audit it, in one transaction.

    The state is read under a row lock, so of two changes at once the second sees the first.
    `actor` is None only for an expiry, which no person decides. `details` go in the audit event;
    to cancel an approved or ordered proposal they need a `reason`. `replaced_by` is the
    generation that cancels it.
    Raises IllegalTransition, ApprovalMismatch, ProposalExpired, or Proposal.DoesNotExist.
    """
    to = State(to)
    if actor is None and to is not State.EXPIRED:
        raise ValueError(f"a person must make a proposal {to}")
    with transaction.atomic():
        proposal: Proposal = Proposal.objects.select_for_update(no_key=True).get(pk=proposal_id)
        current = State(proposal.state)
        if to not in TRANSITIONS[current]:
            raise IllegalTransition(proposal_id, current, to)
        if to is State.APPROVED and proposal.is_overdue():
            raise ProposalExpired(proposal_id, proposal.expires_at)
        if to is State.EXPIRED and not proposal.is_overdue():
            raise ValueError("the time of the proposal has not passed")
        if current in WITH_APPROVAL and to is State.CANCELLED:
            if not str((details or {}).get("reason") or "").strip():
                raise ValueError("cancelling an approved or ordered proposal needs a reason")
        event = dict(details or {})
        now = timezone.now()
        approval = Approval.objects.filter(proposal=proposal, voided_at__isnull=True).first()
        if approval is not None:
            event["approval"] = approval.pk
        if to in WITH_APPROVAL:
            if approval is None or approval.content_hash != content_hash(proposal_id):
                raise ApprovalMismatch(f"proposal {proposal_id} has no approval of its contents")
            event["content_hash"] = approval.content_hash
            proposal.approved_at = approval.approved_at
        else:
            if approval is not None:
                Approval.objects.checked_write(approval.pk, voided_at=now, voided_by=actor)
            proposal.approved_at = None
        if replaced_by is not None:
            event["replaced_by_run"] = replaced_by.pk
        proposal.state = to
        proposal.state_changed_at = now
        proposal.replaced_by = replaced_by
        try:
            Proposal.objects.checked_write(
                proposal_id,
                state=to,
                approved_at=proposal.approved_at,
                state_changed_at=now,
                replaced_by=replaced_by,
            )
        except IntegrityError as exc:
            if _LATE not in str(exc):
                raise
            raise ProposalExpired(proposal_id, proposal.expires_at) from exc
        record_event(
            event_type=_EVENTS[to],
            actor=actor,
            target=proposal,
            payload={**event, "from": current, "to": to},
        )
    return proposal


def lock_proposed() -> list[int]:
    """Lock every proposal that is proposed or approved, and return the ids of those that wait for
    a decision.

    An approval that is under way finishes first, and its proposal is then not in the list. One that
    comes later waits until the caller's transaction ends. The approved ones are locked too, because
    an approval can be voided, and then its proposal is on order no more. An ordered one can only be
    cancelled, and that waits for the tenant row, which the caller holds (decisions.py).
    """
    rows = (
        Proposal.objects.select_for_update(no_key=True)
        .filter(state__in=[State.PROPOSED, State.APPROVED])
        .order_by("pk")
        .values_list("pk", "state")
    )
    return [pk for pk, state in rows if state == State.PROPOSED]
