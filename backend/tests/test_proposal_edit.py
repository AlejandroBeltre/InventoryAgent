"""S5-16 (FR-F2, FR-F3, NFR-3): a buyer changes quantities and removes items before the approval."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from accounts.models import User
from audit.models import AuditEvent
from django.db import connection, transaction
from proposals import decisions, services
from proposals.contents import content_hash
from proposals.decisions import approve_proposal, revise_proposal
from proposals.edits import LineEdit, edit_proposal, quantity_problem
from proposals.expiry import expire_overdue
from proposals.models import Approval, Proposal, ProposalEdit, ProposalLine, RiskCheck, State
from proposals.serializers import MAX_EDITED_LINES
from tenants.context import tenant_context
from tenants.models import Tenant

from tests.harness.endpoints import _seed_line
from tests.harness.world import PASSWORD, World
from tests.membership_helpers import member
from tests.mfa_helpers import enable_mfa
from tests.test_proposal_approvals import bring_to, line_of, order
from tests.test_proposal_decisions import (
    POSTGRES,
    answer,
    body_for,
    cap,
    change_member,
    decide,
    detail,
    post,
)
from tests.test_proposal_expiry import at
from tests.test_proposal_states import a_proposal
from tests.test_proposals import forecast_run, get, make_item, tenant

__all__ = ["order", "tenant"]  # fixtures. The order: 24 of A and of B from Main, 12 in a box

D = Decimal


def ids(order: Proposal) -> tuple[int, int]:
    with tenant_context(order.tenant):
        return line_of(order, "A").pk, line_of(order, "B").pk


def edit(order: Proposal, user: User, language: str = "en", **changes: Any) -> Any:
    """The request of somebody who just read the order, with these changes."""
    body = {"content_hash": detail(order, user)["content_hash"], **changes}
    return post("edit", order.pk, user, body, language)


def quantity(line: int, value: Any) -> list[dict[str, Any]]:
    return [{"line": line, "quantity": value}]


def unchanged(order: Proposal, revision: int = 1) -> bool:
    with tenant_context(order.tenant):
        current = Proposal.objects.get(pk=order.pk)
        lines = current.lines.filter(removed_at__isnull=True)
        return (
            current.revision == revision
            and {line.quantity for line in lines} == {D(24)}
            and lines.count() == 2
            and not ProposalEdit.objects.exists()
            and not AuditEvent.objects.filter(event_type="proposal.edited").exists()
        )


# ---- editing ------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["buyer", "admin"])
def test_a_buyer_or_an_admin_changes_and_removes(
    world: World, tenant: Tenant, order: Proposal, role: str
) -> None:
    user, (a, b) = world.a.users[role], ids(order)
    shown = detail(order, user)
    assert (shown["edit_refusal"], shown["last_edit"], shown["removed_lines"]) == (None, None, [])
    # No MFA proof: this user never enrolled.
    response = edit(order, user, lines=quantity(a, "36"), remove=[b])
    assert response.status_code == 200, response.content
    body = response.json()
    assert (body["state"], body["revision"], body["total"]) == ("proposed", 2, "90.00")
    assert body["line_count"] == 1
    assert body["content_hash"] != shown["content_hash"]
    assert body["expires_at"] == shown["expires_at"]
    person = {"id": user.pk, "email": user.email}
    assert body["editors"] == [person]
    assert body["last_edit"]["edited_by"] == person
    (removed,) = body["removed_lines"]
    assert removed.pop("removed_at")
    removed_item = removed["item"]
    assert removed == {
        "id": b,
        "item": removed_item,
        "item_sku": "B",
        "item_name": removed["item_name"],
        "stock_unit": removed["stock_unit"],
        "proposed_quantity": "24.000",
    }
    with tenant_context(tenant):
        # Every check ran on the new contents, and none is left for the removed line.
        checks = RiskCheck.objects.filter(revision=2)
        assert set(checks.values_list("line_id", flat=True)) == {a, None}
        kinds = set(RiskCheck.objects.filter(revision=1).values_list("kind", flat=True))
        assert set(checks.values_list("kind", flat=True)) == kinds
        event = AuditEvent.objects.get(event_type="proposal.edited")
        assert event.actor_id == user.pk
        assert event.payload["content_hash"] == [shown["content_hash"], body["content_hash"]]
        lines = AuditEvent.objects.get(event_type="proposal_line.edited").payload["lines"]
        assert lines == [
            {"id": a, "quantity": ["24.000", "36.000"]},
            {"id": b, "removed": True, "item": removed_item, "quantity": "24.000"},
        ]


def test_everyone_in_the_team_sees_who_edited_it(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    """Owner decision 2026-12-28, view-only users included."""
    buyer, (a, _b) = world.a.users["buyer"], ids(order)
    assert edit(order, buyer, remove=[a]).status_code == 200
    shown = detail(order, world.a.users["viewer"])
    assert shown["last_edit"]["edited_by"] == {"id": buyer.pk, "email": buyer.email}


def test_the_approver_sees_a_high_risk_that_an_edit_removed(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Owner decision 2026-12-28. One flag went with its item, one with the lower total."""
    buyer, approver = world.a.users["buyer"], world.a.users["approver"]
    enable_mfa(approver)
    with tenant_context(tenant):
        cap("59.99")
        make_item("B")
        with monkeypatch.context() as patch:
            patch.setattr("proposals.risk.check_duplicate", None)  # crashes, so it is high
            order = a_proposal(world)
    a, b = ids(order)
    assert detail(order, approver)["risk_severity"] == "HIGH"
    assert edit(order, buyer, lines=quantity(a, "12"), remove=[b]).status_code == 200
    shown = detail(order, approver)
    assert (shown["risk_severity"], shown["approve_refusal"]) == ("MEDIUM", None)
    with tenant_context(tenant):
        names = {pk: ProposalLine.objects.get(pk=pk).item_name for pk in (a, b)}
        edited_at = ProposalEdit.objects.get().edited_at
    flags = {(row["kind"], row["item_name"]) for row in shown["earlier_high_risks"]}
    assert flags == {("BUDGET_CAP", None), ("DUPLICATE", names[a]), ("DUPLICATE", names[b])}
    for row in shown["earlier_high_risks"]:
        assert row["edited_by"] == {"id": buyer.pk, "email": buyer.email}
        assert datetime.fromisoformat(row["cleared_at"]) >= edited_at
    # The checks run again after the edit: the flags still name it, not the re-check.
    with tenant_context(tenant):
        cap("1.00")
    assert answer(decide("approve", order, approver)) == (409, "risk_changed")
    assert detail(order, approver)["earlier_high_risks"] == []  # high risk now
    with tenant_context(tenant):
        cap(None)
    assert answer(decide("approve", order, approver)) == (409, "risk_changed")
    rows = {row["kind"]: row["edited_by"] for row in detail(order, approver)["earlier_high_risks"]}
    assert rows["BUDGET_CAP"] is None
    assert rows["DUPLICATE"] == {"id": buyer.pk, "email": buyer.email}


def test_the_proposed_quantity_stays_after_an_edit(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    """The approver sees what the system had proposed, also when the line was edited before it was
    removed."""
    buyer, (a, _b) = world.a.users["buyer"], ids(order)
    assert edit(order, buyer, lines=quantity(a, "36")).status_code == 200
    line = next(row for row in get(world, "proposalline", proposal=order.pk) if row["id"] == a)
    assert (line["quantity"], line["plan"]["numbers"]["quantity"]) == ("36.000", "24.000")
    removed: Any = edit(order, buyer, remove=[a]).json()["removed_lines"]
    assert [row["proposed_quantity"] for row in removed] == ["24.000"]


@pytest.mark.parametrize("role", ["approver", "viewer"])
def test_the_other_roles_cannot_edit(
    world: World, tenant: Tenant, order: Proposal, role: str
) -> None:
    user, (a, _b) = world.a.users[role], ids(order)
    assert detail(order, user)["edit_refusal"] == "role"
    assert answer(edit(order, user, remove=[a])) == (403, "permission_denied")
    assert unchanged(order)


def test_a_role_that_was_removed_meanwhile_does_not_count(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    buyer, (a, _b) = world.a.users["buyer"], ids(order)
    with tenant_context(tenant):
        seen = content_hash(order.pk)
        change_member(buyer, role="viewer")
        with pytest.raises(decisions.Refused, match="role"):
            revise_proposal(order.pk, actor=buyer, quantities={}, remove=[a], seen_hash=seen)
    assert unchanged(order)


# ---- what the supplier accepts ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("moq", "pack", "asked", "rule", "nearest"),
    [
        ("20", "10", "20", None, []),
        ("20", "10", "130", None, []),
        ("20", "10", "10", "below_minimum_order", ["20"]),
        ("20", "10", "19.999", "below_minimum_order", ["20"]),
        ("20", "10", "45", "not_whole_packs", ["40", "50"]),
        ("20", "10", "20.001", "not_whole_packs", ["20", "30"]),
        # The minimum is not whole packs itself: the first valid quantity is above it.
        ("25", "10", "25", "not_whole_packs", ["30"]),
        ("25", "10", "24", "below_minimum_order", ["30"]),
        ("1", "12", "5", "not_whole_packs", ["12"]),
        ("12.5", "2.5", "17.5", None, []),
        ("12.5", "2.5", "13", "not_whole_packs", ["12.5", "15"]),
        ("0.001", "0.001", "0.003", None, []),
        # Nothing is suggested that is too large for an order.
        ("1", "0.333", "99999999999.999", "not_whole_packs", ["99999999999.900"]),
    ],
)
def test_the_quantities_that_a_supplier_accepts(
    world: World,
    tenant: Tenant,
    order: Proposal,
    moq: str,
    pack: str,
    asked: str,
    rule: str | None,
    nearest: list[str],
) -> None:
    with tenant_context(tenant):
        line = ProposalLine.objects.select_related("plan").get(pk=ids(order)[0])
        line.pack_size = D(pack)
        line.plan.inputs["moq"] = moq
        problem = quantity_problem(line, D(asked))
    if rule is None:
        assert problem is None
    else:
        assert problem is not None
        assert (problem.rule.value, list(problem.nearest)) == (rule, [D(n) for n in nearest])


def test_a_refused_quantity_names_the_nearest_ones(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    buyer, (a, b) = world.a.users["buyer"], ids(order)
    lines = [{"line": a, "quantity": "30"}, {"line": b, "quantity": "0.5"}]
    response = edit(order, buyer, lines=lines)
    assert answer(response) == (400, "quantities_refused")
    first, second = response.json()["lines"]
    assert first == {
        "line": a,
        "code": "not_whole_packs",
        "message": "The supplier sells whole packs only. The nearest quantities are 24 and 36.",
        "nearest": ["24.000", "36.000"],
    }
    assert (second["line"], second["code"], second["nearest"]) == (
        b,
        "below_minimum_order",
        ["12.000"],
    )
    spanish = edit(order, buyer, "es", lines=lines).json()
    assert spanish["detail"].startswith("El proveedor no acepta")
    assert spanish["lines"][0]["message"].endswith("son 24 y 36.")
    # One refused quantity stops the whole edit.
    mixed = [{"line": a, "quantity": "36"}, {"line": b, "quantity": "13"}]
    assert answer(edit(order, buyer, lines=mixed)) == (400, "quantities_refused")
    assert unchanged(order)


def test_the_rule_is_the_one_the_order_was_made_with(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    buyer, (a, _b) = world.a.users["buyer"], ids(order)
    with tenant_context(tenant):
        part = line_of(order, "A").supplier_part
        part.moq, part.pack_size = D(100), D(50)
        part.save()
    assert edit(order, buyer, lines=quantity(a, "12")).status_code == 200


def test_another_supplier_has_its_own_minimum(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    """No endpoint changes the supplier, but edits.py can."""
    buyer, (a, _b) = world.a.users["buyer"], ids(order)
    with tenant_context(tenant):
        other = line_of(order, "A").item.supplier_parts.get(supplier__name="Other")
        other.moq = D(18)
        other.save()
        edit_proposal(order.pk, actor=buyer, supplier_id=other.supplier_id)
    response = edit(order, buyer, lines=quantity(a, "12"))
    assert answer(response) == (400, "quantities_refused")
    assert response.json()["lines"][0]["nearest"] == ["18.000"]


# ---- requests that do not fit -------------------------------------------------------------------


def test_a_line_that_was_not_touched_may_be_sent_as_it_is(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    """Also when the supplier would not accept it. An edit that changes nothing is no revision."""
    admin, buyer, (a, b) = world.a.users["admin"], world.a.users["buyer"], ids(order)
    assert edit(order, buyer, lines=quantity(a, "24.000")).status_code == 200
    assert unchanged(order)
    with tenant_context(tenant):
        edit_proposal(order.pk, actor=admin, lines={a: LineEdit(quantity=D(13))})
    lines = [{"line": a, "quantity": "13"}, {"line": b, "quantity": "36"}]
    assert edit(order, buyer, lines=lines).status_code == 200


def test_an_order_keeps_a_line(world: World, tenant: Tenant, order: Proposal) -> None:
    response = edit(order, world.a.users["buyer"], remove=list(ids(order)))
    assert answer(response) == (400, "no_lines_left")
    assert unchanged(order)


TOO_LARGE = pytest.param("too large", marks=POSTGRES)  # SQLite cannot even compare it


@pytest.mark.parametrize("kind", ["missing", TOO_LARGE, "other tenant", "other order", "removed"])
@pytest.mark.parametrize("change", ["lines", "remove"])
def test_only_lines_of_the_order(
    world: World, tenant: Tenant, order: Proposal, kind: str, change: str
) -> None:
    """A line of another tenant is answered like one that does not exist."""
    buyer, (a, _b) = world.a.users["buyer"], ids(order)
    line, revision = 10**20 if kind == "too large" else 10**9, 1
    if kind == "other order":
        with tenant_context(tenant):
            line = _seed_line(tenant).pk
    if kind == "other tenant":
        with tenant_context(world.b.tenant):
            line = _seed_line(world.b.tenant).pk
    if kind == "removed":
        assert edit(order, buyer, remove=[a]).status_code == 200
        line, revision = a, 2
    value: Any = [line] if change == "remove" else quantity(line, "12")
    response = edit(order, buyer, **{change: value})
    assert answer(response) == (400, "unknown_lines")
    assert str(line) not in response.content.decode()
    with tenant_context(tenant):
        assert Proposal.objects.get(pk=order.pk).revision == revision


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"lines": [], "remove": []},
        {"lines": None},
        {"lines": "A"},
        {"lines": [{"line": "A", "quantity": "36"}]},
        {"lines": [{"line": "A"}]},
        {"remove": ["1"]},
        {"remove": [True]},
        {"remove": ["A", "A"]},
        {"remove": [0]},
        *(
            {"lines": [{"line": "A", "quantity": bad}]}
            for bad in ("0", "-12", "12.0001", "1e2", "12,5", "", None, 36.0, "9" * 12, "NaN")
        ),
        {"lines": [{"line": "A", "quantity": "12"}, {"line": "A", "quantity": "24"}]},
        {"lines": [{"line": "A", "quantity": "12"}], "remove": ["A"]},
        {"remove": ["A"], "content_hash": None},
        {"remove": ["A"], "content_hash": ""},
        {"remove": ["A"], "content_hash": "x" * 81},
    ],
)
def test_a_bad_body_is_refused(world: World, order: Proposal, changes: dict[str, Any]) -> None:
    """ "A" stands for the id of a line, except where the text itself is the mistake."""
    a, _b = ids(order)
    real = {**changes}
    if isinstance(rows := changes.get("lines"), list) and rows != [{"line": "A", "quantity": "36"}]:
        real["lines"] = [{**row, "line": a} for row in rows]
    if "remove" in changes:
        real["remove"] = [a if row == "A" else row for row in changes["remove"]]
    assert answer(edit(order, world.a.users["buyer"], **real)) == (400, "invalid_request")
    assert unchanged(order)


@pytest.mark.parametrize("change", ["lines", "remove"])
def test_a_request_has_a_largest_size(world: World, order: Proposal, change: str) -> None:
    # Nothing in it is valid, but the answer is about the size only.
    value: Any = [0] * (MAX_EDITED_LINES + 1)
    response = edit(order, world.a.users["buyer"], **{change: value})
    assert answer(response) == (400, "invalid_request")
    errors = response.content.decode()
    assert errors.count('"code":"max_length"') == 1 and len(errors) < 1000
    assert unchanged(order)


def test_prices_and_the_supplier_are_not_editable(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    """What the API does not know is ignored, as everywhere in it."""
    a, _b = ids(order)
    lines = [{"line": a, "quantity": "36", "unit_cost": "0.0100"}]
    response = edit(order, world.a.users["buyer"], lines=lines, supplier=1, supplier_id=1)
    assert response.status_code == 200
    with tenant_context(tenant):
        line = ProposalLine.objects.get(pk=a)
        assert (line.quantity, line.unit_cost) == (D(36), D("2.5"))
        assert Proposal.objects.get(pk=order.pk).supplier_id == order.supplier_id


# ---- when ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("state", [s for s in State if s is not State.PROPOSED])
def test_only_a_proposal_that_waits_is_edited(
    world: World, tenant: Tenant, order: Proposal, state: State
) -> None:
    """An approved order is cancelled, not edited: the owner asked for edits before the approval."""
    buyer, (a, _b) = world.a.users["buyer"], ids(order)
    with tenant_context(tenant):
        bring_to(world, order, state)
    code = "proposal_expired" if state is State.EXPIRED else "proposal_not_waiting"
    assert detail(order, buyer)["edit_refusal"] == code
    assert answer(edit(order, buyer, remove=[a])) == (409, code)
    assert unchanged(order)


def test_one_whose_time_has_passed_is_not_edited(
    world: World, tenant: Tenant, order: Proposal, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when the job that expires it never ran."""
    buyer, (a, _b) = world.a.users["buyer"], ids(order)
    with tenant_context(tenant):
        seen = content_hash(order.pk)
        at(monkeypatch, order.expires_at)
        with pytest.raises(decisions.Refused, match="proposal_expired"):
            revise_proposal(order.pk, actor=buyer, quantities={}, remove=[a], seen_hash=seen)
        assert not ProposalEdit.objects.exists()
        at(monkeypatch, order.expires_at - timedelta(seconds=1))
        revise_proposal(order.pk, actor=buyer, quantities={}, remove=[a], seen_hash=seen)


def test_contents_that_changed_since_they_were_read(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    """Two people with the same page open: the second does not undo what the first did."""
    buyer, admin, (a, b) = world.a.users["buyer"], world.a.users["admin"], ids(order)
    old = detail(order, buyer)["content_hash"]
    assert edit(order, admin, lines=quantity(a, "36")).status_code == 200
    response = edit(order, buyer, remove=[b], content_hash=old)
    assert answer(response) == (409, "proposal_changed")
    assert detail(order, buyer)["line_count"] == 2


# ---- the approval after an edit -----------------------------------------------------------------


def test_an_editor_cannot_decide_afterwards_and_the_approver_must_look_again(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    """AC-2, with an editor who becomes an approver."""
    approver = world.a.users["approver"]
    editor = member(User.objects.create_user("editor@example.com", PASSWORD), tenant, "buyer").user
    for user in (approver, editor):
        enable_mfa(user)
    a, _b = ids(order)
    seen = body_for("approve", detail(order, approver))
    assert edit(order, editor, lines=quantity(a, "36")).status_code == 200
    assert answer(post("approve", order.pk, approver, seen)) == (409, "proposal_changed")
    change_member(editor, role="approver")
    for verb in ("approve", "reject"):
        assert answer(decide(verb, order, editor)) == (403, "editor")
    assert decide("approve", order, approver).status_code == 200


def test_another_tenants_order_is_a_404(world: World, tenant: Tenant, order: Proposal) -> None:
    a, _b = ids(order)
    buyer = world.b.users["buyer"]
    foreign = post("edit", order.pk, buyer, {"remove": [a], "content_hash": "1:x"})
    missing = post("edit", 10**9, buyer, {"remove": [a], "content_hash": "1:x"})
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json()
    # Also with a body that is not valid.
    assert post("edit", order.pk, buyer, {}).status_code == 404
    assert unchanged(order)


def test_a_wait_that_takes_too_long_is_an_answer(
    world: World, tenant: Tenant, order: Proposal, monkeypatch: pytest.MonkeyPatch
) -> None:
    def busy(*_args: Any, **_kwargs: Any) -> None:
        raise decisions.Busy

    monkeypatch.setattr(decisions, "revise_proposal", busy)
    a, _b = ids(order)
    assert answer(edit(order, world.a.users["buyer"], remove=[a])) == (409, "proposal_busy")


Race = tuple[Tenant, User, User, Proposal]


@pytest.fixture
def race(transactional_audit_db: None) -> Race:
    """An order of one line, its buyer and an approver, committed so that a thread sees them."""
    tenant = Tenant.objects.create(name="Race", slug="race")
    buyer, approver = [
        member(User.objects.create_user(f"{role}@example.com", PASSWORD), tenant, role).user
        for role in ("buyer", "approver")
    ]
    with tenant_context(tenant):
        forecast_run(buyer)
        make_item("A")
        services.generate(buyer)
        return tenant, buyer, approver, Proposal.objects.get()


def while_waiting(tenant: Tenant, first: Callable[[], object], second: Callable[[], object]) -> str:
    """What `second` ends with when it comes while `first` is under way."""
    outcome: list[str] = []

    def run() -> None:
        try:
            with tenant_context(tenant):
                second()
            outcome.append("done")
        except decisions.Refused as exc:
            outcome.append(exc.reason.value)
        except Exception as exc:  # noqa: BLE001
            outcome.append(type(exc).__name__)
        finally:
            connection.close()

    thread = threading.Thread(target=run)
    with tenant_context(tenant), transaction.atomic():
        first()
        thread.start()
        thread.join(1)
        assert thread.is_alive()
    thread.join(20)
    (result,) = outcome
    return result


def race_steps(race: Race) -> tuple[Callable[[], object], Callable[[], object]]:
    """An edit and an approval by two people who read the same contents."""
    tenant, buyer, approver, order = race
    with tenant_context(tenant):
        line, seen = order.lines.get().pk, content_hash(order.pk)

    def revise() -> None:
        revise_proposal(order.pk, actor=buyer, quantities={line: D(36)}, remove=[], seen_hash=seen)

    def approve() -> None:
        approve_proposal(
            order.pk,
            actor=approver,
            check_mfa=lambda: None,
            seen_hash=seen,
            seen_revision=1,
            reason="x",
        )

    return revise, approve


@POSTGRES
def test_an_approval_waits_for_an_edit_and_then_refuses(race: Race) -> None:
    """The approval never covers contents that the approver did not see."""
    revise, approve = race_steps(race)
    assert while_waiting(race[0], revise, approve) == "ProposalChanged"


@POSTGRES
def test_an_edit_waits_for_an_approval_and_leaves_it_alone(race: Race) -> None:
    tenant, _buyer, _approver, order = race
    revise, approve = race_steps(race)
    assert while_waiting(tenant, approve, revise) == "proposal_not_waiting"
    with tenant_context(tenant):
        assert Proposal.objects.get(pk=order.pk).state == State.APPROVED
        assert Approval.objects.get().voided_at is None
        assert not ProposalEdit.objects.exists()


@POSTGRES
@pytest.mark.parametrize("other", ["generation", "expiry"])
def test_an_edit_waits_for_what_ends_the_proposal(
    race: Race, other: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, buyer, _approver, order = race
    revise, _approve = race_steps(race)
    if other == "expiry":
        at(monkeypatch, order.expires_at)
    else:
        with tenant_context(tenant):
            forecast_run(buyer)

    def end() -> None:
        if other == "expiry":
            assert expire_overdue() == 1
        else:
            services.generate(buyer)

    code = "proposal_not_waiting" if other == "generation" else "proposal_expired"
    assert while_waiting(tenant, end, revise) == code
    with tenant_context(tenant):
        assert not ProposalEdit.objects.exists()
