"""An approved order as a draft requisition for an ERP. It only reads: it sends nothing, and it
neither approves an order nor marks it as ordered."""

from __future__ import annotations

from datetime import UTC
from uuid import UUID, uuid5

from proposals.contents import content_hash
from proposals.decisions import pdf_refusal
from proposals.models import Approval, Proposal, ProposalLine, State
from proposals.states import ApprovalMismatch

from .schema import DraftRequisition, RequisitionLine

# Never change it, or the text in `idempotency_key`: an order that was sent would get a new key,
# and be sent twice.
_NAMESPACE = UUID("d387563b-2e23-4b11-98d0-7418406fb414")


class NotSendable(Exception):
    """The order is not approved, was already placed, or has something that is inactive now."""


def idempotency_key(proposal: Proposal) -> UUID:
    """The one key of this proposal, the same in every attempt and after every edit.

    It is computed from columns that a database trigger keeps from changing, so it needs no column
    of its own. The moment of creation is part of it because two databases, such as a test and a
    live one, or one restored from a backup, give the same ids to different proposals.
    """
    created = proposal.created_at.astimezone(UTC).isoformat(timespec="microseconds")
    return uuid5(_NAMESPACE, f"proposal:{proposal.tenant_id}:{proposal.pk}:{created}")


def draft_requisition(proposal_id: int) -> DraftRequisition:
    """Exactly what was approved, from the frozen copies on the order.

    Raises NotSendable, ApprovalMismatch, Proposal.DoesNotExist, or InvalidRecord for an order that
    has no currency. A caller that sends it must hold the lock of the proposal, so that nobody
    cancels the order meanwhile.
    """
    proposal: Proposal = Proposal.objects.get(pk=proposal_id)
    if proposal.state != State.APPROVED:
        raise NotSendable(f"proposal {proposal_id} is {proposal.state}")
    if refusal := pdf_refusal(proposal):  # the same rule as to print it or mark it as ordered
        raise NotSendable(f"proposal {proposal_id}: {refusal}")
    approval: Approval = proposal.approvals.get(voided_at__isnull=True)
    if approval.content_hash != content_hash(proposal_id):
        raise ApprovalMismatch(f"proposal {proposal_id} has other contents than its approval")
    lines = ProposalLine.objects.filter(proposal=proposal, removed_at__isnull=True).order_by("pk")
    return DraftRequisition(
        idempotency_key=idempotency_key(proposal),
        proposal_number=proposal.pk,
        content_hash=approval.content_hash,
        supplier_name=proposal.supplier_name,
        currency=proposal.currency_code or "",
        lines=tuple(
            RequisitionLine(
                sku=line.item_sku,
                item_name=line.item_name,
                stock_unit=line.stock_unit,
                quantity=line.quantity,
                unit_cost=line.unit_cost,
            )
            for line in lines
        ),
    )
