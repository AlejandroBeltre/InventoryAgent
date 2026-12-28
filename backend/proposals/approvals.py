"""Approve a proposal, bound to the hash of its contents (FR-F3).

`approve` checks WHAT is approved, not WHO approves. decisions.py is its only caller. It checks the
role, a fresh MFA, that the approver neither created nor edited the proposal, and its risk, under
the row lock of the proposal and in the same transaction.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from django.db import transaction
from django.utils import timezone

from .contents import content_hash
from .models import REASON_LENGTH, Approval, Proposal, State
from .states import TRANSITIONS, IllegalTransition, change_state


class ProposalChanged(Exception):
    """The contents are not the ones that the approver saw."""


def approve(
    proposal_id: int,
    *,
    actor: Any,
    reason: str,
    seen_hash: str,
    details: Mapping[str, Any] | None = None,
) -> Approval:
    """Approve the contents whose hash is `seen_hash`, or nothing. `details` go in the audit event.

    Raises IllegalTransition, ProposalChanged, states.ProposalExpired or Proposal.DoesNotExist, and
    ValueError for a reason that is empty or too long.
    """
    reason = reason.strip()
    if not 0 < len(reason) <= REASON_LENGTH:
        raise ValueError(f"an approval needs a reason of at most {REASON_LENGTH} characters")
    with transaction.atomic():
        proposal: Proposal = Proposal.objects.select_for_update(no_key=True).get(pk=proposal_id)
        if State.APPROVED not in TRANSITIONS[State(proposal.state)]:
            raise IllegalTransition(proposal_id, State(proposal.state), State.APPROVED)
        if seen_hash != content_hash(proposal_id):
            raise ProposalChanged(f"proposal {proposal_id} changed after it was read")
        approval: Approval = Approval.objects.create(
            proposal=proposal,
            content_hash=seen_hash,
            approved_by=actor,
            approved_at=timezone.now(),
            reason=reason,
        )
        change_state(
            proposal_id, State.APPROVED, actor=actor, details={**(details or {}), "reason": reason}
        )
    return approval
