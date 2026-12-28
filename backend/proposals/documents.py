"""The stored PDF of an approved or ordered purchase order (FR-F7). Nothing is sent to anybody.

`order_pdf` returns the document in the active language. The first request for an approval, state
and language makes it, and later ones get the same file. It prints only what was approved: the
frozen names, units and costs of the lines, whose hash must still be the one of the approval. It
names no person, and leaves out the reason of the approval, because a buyer may give it to the
supplier.

A proposal that waits, was rejected, expired or was cancelled has no PDF. A copy that somebody
downloaded before a cancellation stays as it was, so its footer says to check the status.

The files are in ORDER_PDF_DIR, a Railway volume in production (NFR-8), and the database has their
SHA-256. A file that is missing or has other contents is never served: that is logged, and a new
document is made from the same frozen contents, with its own row and audit event.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from audit.services import record_event
from django.conf import settings
from django.utils import timezone
from django.utils.translation import get_language
from tenants.context import get_current_tenant

from .contents import content_hash
from .decisions import Refused, one_decision, pdf_refusal
from .models import Approval, OrderDocument, Placement, Proposal, ProposalLine
from .pdf import PrintedLine, PrintedOrder, render
from .states import ApprovalMismatch

logger = logging.getLogger(__name__)


class StorageFailed(Exception):
    """The document could not be written to or read from the disk."""


def order_pdf(proposal_id: int, actor: Any) -> bytes:
    """Raises Refused, ApprovalMismatch, Busy, StorageFailed or Proposal.DoesNotExist."""
    language = (get_language() or settings.LANGUAGE_CODE).split("-")[0]
    # A stored one needs no lock: it is the document of the state that was read here.
    stored = _stored(Proposal.objects.get(pk=proposal_id), language)
    if stored and (content := _read(stored)):
        return content
    with one_decision():
        # The state cannot change meanwhile, and two first requests make one document.
        proposal: Proposal = Proposal.objects.select_for_update(no_key=True).get(pk=proposal_id)
        missing, stored = stored, _stored(proposal, language)
        if stored and stored != missing and (content := _read(stored)):
            return content
        approval: Approval = proposal.approvals.get(voided_at__isnull=True)
        if approval.content_hash != content_hash(proposal_id):
            raise ApprovalMismatch(f"proposal {proposal_id} has other contents than its approval")
        now = timezone.now()
        content = render(_printed(proposal, approval, now))
        document = OrderDocument(
            proposal=proposal,
            approval=approval,
            state=proposal.state,
            language=language,
            file_name=f"{proposal.tenant_id}/{uuid.uuid4().hex}.pdf",
            sha256=hashlib.sha256(content).hexdigest(),
            created_by=actor,
            created_at=now,
        )
        _write(document, content)
        document.save()
        record_event(
            event_type="proposal.pdf_created",
            actor=actor,
            target=proposal,
            payload={
                "document": document.pk,
                "approval": approval.pk,
                "state": proposal.state,
                "language": language,
                "sha256": document.sha256,
                "replaces": stored.pk if stored else None,
            },
        )
    return content


def _stored(proposal: Proposal, language: str) -> OrderDocument | None:
    """The latest document of the valid approval and the state. Raises Refused."""
    if reason_against := pdf_refusal(proposal):
        raise Refused(reason_against)
    document: OrderDocument | None = OrderDocument.objects.filter(
        approval__proposal=proposal,
        approval__voided_at__isnull=True,
        state=proposal.state,
        language=language,
    ).last()
    return document


def _printed(proposal: Proposal, approval: Approval, now: datetime) -> PrintedOrder:
    placement: Placement | None = proposal.placements.first()
    lines = ProposalLine.objects.filter(proposal=proposal, removed_at__isnull=True)
    return PrintedOrder(
        number=proposal.pk,
        buyer=get_current_tenant().name,
        supplier=proposal.supplier_name,
        currency=proposal.currency_code,
        approved_at=approval.approved_at,
        content_hash=approval.content_hash,
        order_reference=placement.order_reference if placement else None,
        placed_at=placement.placed_at if placement else None,
        created_at=now,
        lines=[
            PrintedLine(
                sku=line.item_sku,
                name=line.item_name,
                stock_unit=line.stock_unit,
                pack_size=line.pack_size,
                pack_unit=line.pack_unit,
                quantity=line.quantity,
                unit_cost=line.unit_cost,
                amount=line.amount,
            )
            for line in lines.order_by("pk")
        ],
    )


def _path(document: OrderDocument) -> Path:
    if not settings.ORDER_PDF_DIR:
        raise StorageFailed("ORDER_PDF_DIR is not set")
    return Path(settings.ORDER_PDF_DIR) / document.file_name


def _read(document: OrderDocument) -> bytes | None:
    try:
        content = _path(document).read_bytes()
    except FileNotFoundError:
        logger.error("PDF %s of an order is missing on the disk", document.pk)
        return None
    except OSError as exc:
        raise StorageFailed(f"PDF {document.pk} cannot be read") from exc
    if hashlib.sha256(content).hexdigest() != document.sha256:
        logger.error("PDF %s of an order was changed on the disk", document.pk)
        return None
    return content


def _write(document: OrderDocument, content: bytes) -> None:
    """Before the row. When the transaction fails, a file without a row stays, and nothing reads
    it."""
    path = _path(document)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    except OSError as exc:
        raise StorageFailed("the PDF of an order cannot be written") from exc
