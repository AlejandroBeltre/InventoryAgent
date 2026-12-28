"""Approve a proposal, bound to the hash of its contents (FR-F3).

`approve` checks WHAT is approved, not WHO approves. decisions.py is its only caller. It checks the
role, a fresh MFA, that the approver neither created nor edited the proposal, and its risk, under
the row lock of the proposal and in the same transaction.

The approver writes one text: a justification for a high-risk order (FR-F4), a reason for any other.
The database refuses an approval with the wrong one.
"""

from __future__ import annotations

from typing import Any

from django.db import transaction
from django.utils import timezone

from engine.risk import RiskSeverity

from .contents import content_hash
from .models import REASON_LENGTH, Approval, Proposal, State
from .risk import risk_severity, with_risk
from .states import TRANSITIONS, IllegalTransition, change_state


class ProposalChanged(Exception):
    """The contents are not the ones that the approver saw."""


class WrongText(Exception):
    """`field` is the text that is missing, or the one that this order does not take."""

    def __init__(self, field: str, *, missing: bool) -> None:
        super().__init__(f"{field} is {'missing' if missing else 'not for this order'}")
        self.field = field
        self.missing = missing


def approve(
    proposal_id: int,
    *,
    actor: Any,
    seen_hash: str,
    reason: str = "",
    justification: str = "",
) -> Approval:
    """Approve the contents whose hash is `seen_hash`, or nothing. Which text it takes depends on
    the stored risk checks of the current revision, which decisions.py has just run again.

    Raises IllegalTransition, ProposalChanged, states.ProposalExpired or Proposal.DoesNotExist,
    WrongText, or ValueError for a text that is too long.
    """
    texts = {"reason": reason.strip(), "justification": justification.strip()}
    with transaction.atomic():
        proposal: Proposal = Proposal.objects.select_for_update(no_key=True).get(pk=proposal_id)
        if State.APPROVED not in TRANSITIONS[State(proposal.state)]:
            raise IllegalTransition(proposal_id, State(proposal.state), State.APPROVED)
        if seen_hash != content_hash(proposal_id):
            raise ProposalChanged(f"proposal {proposal_id} changed after it was read")
        severity = risk_severity(with_risk(Proposal.objects.all()).get(pk=proposal_id))
        needed, other = "reason", "justification"
        if severity is RiskSeverity.HIGH:
            needed, other = other, needed
        if not texts[needed]:
            raise WrongText(needed, missing=True)
        if texts[other]:
            raise WrongText(other, missing=False)
        if len(texts[needed]) > REASON_LENGTH:
            raise ValueError(f"the {needed} of an approval has at most {REASON_LENGTH} characters")
        approval: Approval = Approval.objects.create(
            proposal=proposal,
            content_hash=seen_hash,
            approved_by=actor,
            approved_at=timezone.now(),
            revision=proposal.revision,
            risk_severity=severity.value if severity else None,
            **texts,
        )
        change_state(
            proposal_id,
            State.APPROVED,
            actor=actor,
            details={
                "revision": approval.revision,
                "risk_severity": approval.risk_severity,
                needed: texts[needed],
            },
        )
    return approval
