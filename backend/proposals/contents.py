"""The contents of a proposal in one exact form, and their hash (FR-F3).

Whoever approves sends the hash of what they saw, and the approval keeps it. So the hash covers
everything that defines the order: tenant, proposal, supplier, currency, and for every line its id,
item, supplier part, quantity and unit cost, with the names, the unit and the pack that give those
ids and numbers their meaning. They are the copies on the order, so a change in the catalog neither
changes an order nor voids its approval. Not in it: the state, texts and risk checks, which do
not say what is ordered, and lines that an edit removed.

FORMAT is part of the hash. Raise it with any change of the form. An approval made in an older
format then matches no more: change_state refuses to mark its proposal as ordered, and an edit
voids it as usual.
"""

from __future__ import annotations

import hashlib
import json

from .models import Proposal, ProposalLine

FORMAT = "1"


def canonical_contents(proposal_id: int) -> str:
    """The same text for the same contents, always: read from the database in one query, lines by
    id, numbers with all the decimals of their column. Raises Proposal.DoesNotExist."""
    rows = list(
        ProposalLine.objects.filter(proposal_id=proposal_id, removed_at__isnull=True)
        .order_by("pk")
        .values_list(
            "tenant_id",
            "proposal__supplier_id",
            "proposal__supplier_name",
            "proposal__currency_code",
            "pk",
            "item_id",
            "item_sku",
            "item_name",
            "supplier_part_id",
            "stock_unit",
            "pack_size",
            "pack_unit",
            "quantity",
            "unit_cost",
        )
    )
    if not rows:  # every proposal has a line
        raise Proposal.DoesNotExist(f"no proposal {proposal_id} with lines")
    tenant, supplier, supplier_name, currency = rows[0][:4]
    return json.dumps(
        {
            "format": FORMAT,
            "tenant": tenant,
            "proposal": int(proposal_id),
            "supplier": supplier,
            "supplier_name": supplier_name,
            "currency": currency,
            "lines": [
                {
                    "id": pk,
                    "item": item,
                    "sku": sku,
                    "name": name,
                    "supplier_part": part,
                    "stock_unit": stock_unit,
                    "pack_size": f"{pack_size:.3f}",
                    "pack_unit": pack_unit,
                    "quantity": f"{quantity:.3f}",
                    "unit_cost": f"{unit_cost:.4f}",
                }
                for (
                    *_order,
                    pk,
                    item,
                    sku,
                    name,
                    part,
                    stock_unit,
                    pack_size,
                    pack_unit,
                    quantity,
                    unit_cost,
                ) in rows
            ],
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def content_hash(proposal_id: int) -> str:
    digest = hashlib.sha256(canonical_contents(proposal_id).encode()).hexdigest()
    return f"{FORMAT}:{digest}"
