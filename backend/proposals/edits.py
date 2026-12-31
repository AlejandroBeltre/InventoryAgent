"""Change the contents of a proposal: the only way (FR-F3).

An edit makes a new revision, in one transaction: it voids an approval, so that the proposal waits
for a decision again, changes the rows, records the editor, and runs every risk check again on the
new contents. The editor may not approve the proposal afterwards (FR-F2).

`decisions.revise_proposal` is the only caller, and checks who may edit and when.

The plan and the explanation of a line stay as they were: they say what the system proposed. So the
quantity check still compares with the need until the lead time of the planned supplier, also after
the supplier was changed. `edit_proposal` does not compare the quantity with the minimum order and
the pack size of the supplier: `quantity_problem` does, and whatever offers an edit to people has to
ask it first.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from enum import StrEnum
from typing import Any

from audit.services import record_event
from catalog.models import Item, Supplier, SupplierPart
from catalog.services import lock_active_rows
from django.db import transaction
from django.utils import timezone
from tenants.context import get_current_tenant
from tenants.models import Tenant

from .contents import content_hash
from .models import Proposal, ProposalEdit, ProposalLine, State
from .risk import check_edited_proposal
from .states import change_state

LINES_PER_EVENT = 40  # their old and new values fit in one audit event
LARGEST = Decimal("99999999999.999")  # that the column of a quantity holds
# What LineEdit does not set, so that only its numbers are validated.
_NOT_EDITED = {
    "tenant",
    "proposal",
    "plan",
    "item",
    "supplier_part",
    "item_sku",
    "item_name",
    "stock_unit",
    "pack_size",
    "pack_unit",
    "explanation",
    "removed_at",
}


class NotEditable(Exception):
    """The proposal is in a final state."""


class InvalidEdit(Exception):
    """The edit does not fit the proposal. Nothing was changed."""


class UnknownLines(InvalidEdit):
    """The edit names lines that the proposal does not have, or not any more."""


class NoLinesLeft(InvalidEdit):
    """The edit removes every line."""


@dataclass(frozen=True)
class LineEdit:
    """New values of a line. None leaves the value as it is."""

    quantity: Decimal | None = None  # in stock units
    unit_cost: Decimal | None = None  # per stock unit


class QuantityRule(StrEnum):
    """What a supplier does not accept. The API uses the values as error codes."""

    BELOW_MINIMUM = "below_minimum_order"
    NOT_WHOLE_PACKS = "not_whole_packs"


@dataclass(frozen=True)
class QuantityProblem:
    rule: QuantityRule
    nearest: tuple[Decimal, ...]  # the nearest quantities that the supplier accepts, ascending


def quantity_problem(line: ProposalLine, quantity: Decimal) -> QuantityProblem | None:
    """Why the supplier does not accept this quantity of the line, or None.

    The rule is the one the system proposes by: whole packs, and at least the minimum order. The
    pack is the one on the order, and the minimum the one that the order was planned with, so a
    change in the catalog does not change the rule for an order that exists. After a change of the
    supplier that minimum is not the right one, so the catalog has it.
    """
    pack: Decimal = line.pack_size
    planned = line.supplier_part_id == line.plan.supplier_part_id
    minimum = line.plan.inputs["moq"] if planned else line.supplier_part.moq
    least = max(_whole_packs(Decimal(minimum), pack, ROUND_CEILING), pack)
    if quantity < Decimal(minimum):
        return QuantityProblem(QuantityRule.BELOW_MINIMUM, (least,))
    below = _whole_packs(quantity, pack, ROUND_FLOOR)
    if below == quantity:
        return None
    nearest = tuple(near for near in (below, below + pack) if least <= near <= LARGEST)
    return QuantityProblem(QuantityRule.NOT_WHOLE_PACKS, nearest)


def _whole_packs(quantity: Decimal, pack: Decimal, rounding: str) -> Decimal:
    # Exact: both have at most 14 digits, 3 of them decimals, so all are whole thousandths.
    packs, rest = divmod(int(quantity.scaleb(3)), int(pack.scaleb(3)))
    if rest and rounding == ROUND_CEILING:
        packs += 1
    return packs * pack


def edit_proposal(
    proposal_id: int,
    *,
    actor: Any,
    lines: Mapping[int, LineEdit] | None = None,
    remove: Collection[int] = (),
    supplier_id: int | None = None,
) -> Proposal:
    """Change lines by id, remove lines, or order everything from another supplier.

    With another supplier every line takes that supplier's part of its item and the cost of that
    part, unless `lines` gives a cost. An edit that changes nothing leaves the approval valid.

    Raises NotEditable, InvalidEdit, Proposal.DoesNotExist, django's ValidationError for a number
    that its column cannot hold exactly, or catalog.services.InactiveReference.
    """
    changes = dict(lines or {})
    with transaction.atomic():
        # Two edits at once would not see each other in the budget and split order checks. As in
        # `services.generate`, the tenant row comes before the proposal (accounts/locking.py).
        Tenant.objects.select_for_update(no_key=True).get(pk=get_current_tenant().pk)
        proposal: Proposal = Proposal.objects.select_for_update(no_key=True).get(pk=proposal_id)
        if proposal.state not in (State.PROPOSED, State.APPROVED):
            raise NotEditable(f"proposal {proposal_id} is {proposal.state}")
        rows = {
            line.pk: line
            for line in ProposalLine.objects.filter(proposal=proposal, removed_at__isnull=True)
        }
        if unknown := (set(changes) | set(remove)) - set(rows):
            raise UnknownLines(f"not lines of proposal {proposal_id}: {sorted(unknown)}")
        if both := set(changes) & set(remove):
            raise InvalidEdit(f"lines both changed and removed: {sorted(both)}")
        kept = [line for pk, line in sorted(rows.items()) if pk not in remove]
        if not kept:
            raise NoLinesLeft("a proposal keeps at least one line")

        old = {line.pk: _values(line) for line in kept}
        new = {pk: dict(values) for pk, values in old.items()}
        old_supplier = proposal.supplier_id
        if supplier_id is not None and supplier_id != old_supplier:
            for line_id, part in _parts_of(proposal, supplier_id, kept).items():
                new[line_id].update(
                    supplier_part=part.pk,
                    pack_size=part.pack_size,
                    pack_unit=part.pack_unit,
                    unit_cost=part.unit_cost,
                )
        else:
            supplier_id = old_supplier
        for line_id, change in changes.items():
            line = rows[line_id]
            if change.quantity is not None:
                line.quantity = new[line_id]["quantity"] = change.quantity
            if change.unit_cost is not None:
                line.unit_cost = new[line_id]["unit_cost"] = change.unit_cost
            line.clean_fields(exclude=_NOT_EDITED)
        changed = {
            pk: {name: value for name, value in values.items() if value != old[pk][name]}
            for pk, values in new.items()
            if values != old[pk]
        }
        if not changed and not remove and supplier_id == old_supplier:
            return proposal

        before = content_hash(proposal_id)
        if proposal.state == State.APPROVED:
            proposal = change_state(proposal_id, State.PROPOSED, actor=actor)
        now = timezone.now()
        if supplier_id != old_supplier:
            proposal.supplier_id = supplier_id
            proposal.supplier_name = Supplier.objects.get(pk=supplier_id).name
        proposal.revision += 1
        Proposal.objects.checked_write(
            proposal_id,
            supplier=proposal.supplier_id,
            supplier_name=proposal.supplier_name,
            revision=proposal.revision,
        )
        events: list[dict[str, Any]] = []
        for line_id, values in changed.items():
            events.append({"id": line_id, **{k: [old[line_id][k], v] for k, v in values.items()}})
            ProposalLine.objects.checked_write(line_id, **values)
        for line_id in sorted(remove):
            line = rows[line_id]
            events.append(
                {"id": line_id, "removed": True, "item": line.item_id, "quantity": line.quantity}
            )
            ProposalLine.objects.checked_write(line_id, removed_at=now)
        ProposalEdit.objects.create(
            proposal=proposal, revision=proposal.revision, edited_by=actor, edited_at=now
        )
        _audit(proposal, actor, before, old_supplier, events)
        check_edited_proposal(proposal, actor)
    return proposal


def _values(line: ProposalLine) -> dict[str, Any]:
    return {
        "supplier_part": line.supplier_part_id,
        "pack_size": line.pack_size,
        "pack_unit": line.pack_unit,
        "quantity": line.quantity,
        "unit_cost": line.unit_cost,
    }


def _parts_of(
    proposal: Proposal, supplier_id: int, lines: Sequence[ProposalLine]
) -> dict[int, SupplierPart]:
    """The active part of the supplier for the item of each line, locked in the usual order."""
    if (
        Proposal.objects.filter(run=proposal.run_id, supplier=supplier_id)
        .exclude(pk=proposal.pk)
        .exists()
    ):
        raise InvalidEdit(f"supplier {supplier_id} has a proposal in this run already")
    found = {
        part.item_id: part.pk
        for part in SupplierPart.objects.filter(
            supplier=supplier_id, item__in=[line.item_id for line in lines], is_active=True
        )
    }
    if missing := [line.pk for line in lines if line.item_id not in found]:
        raise InvalidEdit(f"supplier {supplier_id} does not sell the items of lines {missing}")
    lock_active_rows(SupplierPart, set(found.values()))
    lock_active_rows(Item, set(found))
    lock_active_rows(Supplier, {supplier_id})
    units = dict(Item.objects.filter(pk__in=found).values_list("pk", "stock_unit"))
    if other := [line.pk for line in lines if units[line.item_id] != line.stock_unit]:
        # The cost of the part is for the new unit, and the quantity is in the old one.
        raise InvalidEdit(f"the stock unit of the items of lines {other} changed since")
    parts = SupplierPart.objects.in_bulk(found.values())  # again: the cost under the lock
    return {line.pk: parts[found[line.item_id]] for line in lines}


def _audit(
    proposal: Proposal,
    actor: Any,
    before: str,
    old_supplier: int,
    lines: Sequence[dict[str, Any]],
) -> None:
    record_event(
        event_type="proposal.edited",
        actor=actor,
        target=proposal,
        payload={
            "revision": proposal.revision,
            "supplier": [old_supplier, proposal.supplier_id],
            "lines": len(lines),
            "content_hash": [before, content_hash(proposal.pk)],
        },
    )
    for start in range(0, len(lines), LINES_PER_EVENT):
        record_event(
            event_type="proposal_line.edited",
            actor=actor,
            target=proposal,
            payload={"lines": lines[start : start + LINES_PER_EVENT]},
        )
