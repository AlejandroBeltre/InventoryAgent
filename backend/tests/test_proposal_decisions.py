"""S5-03 (FR-F2, FR-F5, NFR-3): who may approve or reject a proposal, and what is checked again at
that moment."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from importlib import import_module
from typing import Any

import pytest
from accounts._write_guard import service_writes
from accounts.models import Membership, MfaCredential, User
from accounts.permissions import lock_allowed_actions
from audit.models import AuditEvent
from catalog.models import Item, Location, Supplier, SupplierPart
from django.db import IntegrityError, connection, transaction
from django.db.migrations.loader import MigrationLoader
from django.urls import reverse
from django.utils import timezone
from history.models import Purchase
from policies.models import PolicySettings
from proposals import decisions, services
from proposals.contents import content_hash
from proposals.decisions import Refusal, Refused, approve_proposal, reject_proposal
from proposals.edits import LineEdit, edit_proposal
from proposals.messages import risk_message
from proposals.models import (
    Approval,
    DirectWriteForbidden,
    Proposal,
    ProposalEdit,
    Rejection,
    RiskCheck,
    State,
)
from proposals.risk import earlier_high_risks, risk_severity, with_risk
from tenants.context import tenant_context
from tenants.models import Tenant

from tests.harness.world import PASSWORD, World
from tests.membership_helpers import member
from tests.mfa_helpers import enable_mfa
from tests.test_proposal_expiry import at
from tests.test_proposal_states import a_proposal, approve_now, move
from tests.test_proposals import forecast_run, get, make_item, part, tenant

__all__ = ["tenant"]  # the fixture

POSTGRES = pytest.mark.skipif(connection.vendor != "postgresql", reason="needs PostgreSQL locks")
BOTH = pytest.mark.parametrize("verb", ["approve", "reject"])
MINUTE = timedelta(minutes=1)


@pytest.fixture
def order(world: World, tenant: Tenant) -> Proposal:
    """24 of A at 2.50 from Main, made by the buyer. No check of it is HIGH."""
    enable_mfa(world.a.users["approver"])
    with tenant_context(tenant):
        return a_proposal(world)


def detail(proposal: Proposal, user: User) -> dict[str, Any]:
    url = reverse("proposals:proposal-detail", args=[proposal.pk])
    response = World.client_for(user).get(url)
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    return body


def body_for(verb: str, shown: dict[str, Any]) -> dict[str, Any]:
    body = {"reason": "Needed for March", "content_hash": shown["content_hash"]}
    return {**body, "revision": shown["revision"]} if verb == "approve" else body


def decide(verb: str, proposal: Proposal, user: User, **changes: Any) -> Any:
    """The request of somebody who just read the proposal, with these changes."""
    body = {**body_for(verb, detail(proposal, user)), **changes}
    return post(verb, proposal.pk, user, body)


def post(verb: str, pk: Any, user: User, body: Any, language: str = "en") -> Any:
    url = reverse(f"proposals:proposal-{verb}", args=[pk])
    client = World.client_for(user)
    return client.post(url, body, format="json", HTTP_ACCEPT_LANGUAGE=language)


def answer(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


def undecided(proposal: Proposal) -> bool:
    with tenant_context(proposal.tenant):
        proposal.refresh_from_db()
        decided = AuditEvent.objects.filter(
            event_type__in=["proposal.approved", "proposal.rejected"]
        ).exists()
        return (
            proposal.state == State.PROPOSED
            and not decided
            and not Approval.objects.exists()
            and not Rejection.objects.exists()
        )


def change_member(user: User, **values: Any) -> None:
    with service_writes():
        Membership.objects.all_tenants().filter(user=user).update(**values)


def cap(amount: str | None) -> None:
    PolicySettings.objects.filter(category=None).update(monthly_budget_cap=amount)


# ---- the two decisions --------------------------------------------------------------------------


def test_an_approver_approves_what_they_saw(world: World, tenant: Tenant, order: Proposal) -> None:
    approver = world.a.users["approver"]
    shown = detail(order, approver)
    assert (shown["approve_refusal"], shown["reject_refusal"]) == (None, None)
    response = decide("approve", order, approver, reason="  Needed\nfor March ")
    assert response.status_code == 200, response.content
    body = response.json()
    assert (body["state"], body["approval"]["reason"]) == ("approved", "Needed\nfor March")
    assert (body["approve_refusal"], body["reject_refusal"]) == ("proposal_not_waiting",) * 2
    assert (body["revision"], body["rejection"]) == (1, None)
    with tenant_context(tenant):
        approval = Approval.objects.get()
        assert (approval.approved_by_id, approval.content_hash) == (
            approver.pk,
            shown["content_hash"],
        )
        event = AuditEvent.objects.get(event_type="proposal.approved")
        assert event.actor_id == approver.pk
        assert event.payload == {
            "from": "proposed",
            "to": "approved",
            "reason": "Needed\nfor March",
            "approval": approval.pk,
            "content_hash": approval.content_hash,
            "revision": 1,
            "risk_severity": "MEDIUM",
        }
        # The checks ran again with the same outcome, so nothing was stored for them.
        assert set(RiskCheck.objects.values_list("revision", flat=True)) == {1}


def test_an_approver_rejects_what_they_saw(world: World, tenant: Tenant, order: Proposal) -> None:
    approver = world.a.users["approver"]
    response = decide("reject", order, approver)
    assert response.status_code == 200, response.content
    body = response.json()
    assert (body["state"], body["approval"]) == ("rejected", None)
    with tenant_context(tenant):
        rejection = Rejection.objects.get()
        assert body["rejection"] == {
            "rejected_by": {"id": approver.pk, "email": approver.email},
            "rejected_at": body["rejection"]["rejected_at"],
            "reason": "Needed for March",
            "content_hash": content_hash(order.pk),
        }
        event = AuditEvent.objects.get(event_type="proposal.rejected")
        assert event.actor_id == approver.pk
        assert event.payload == {
            "from": "proposed",
            "to": "rejected",
            "reason": "Needed for March",
            "rejection": rejection.pk,
            "content_hash": rejection.content_hash,
        }


def test_the_longest_reason_fits_in_the_audit_log(world: World, order: Proposal) -> None:
    response = decide("approve", order, world.a.users["approver"], reason="\U0001f4e6" * 1000)
    assert response.status_code == 200, response.content


@BOTH
@pytest.mark.parametrize(
    "changes",
    [
        {"reason": ""},
        {"reason": " \n "},
        {"reason": None},
        {"reason": 5},
        {"reason": "x" * 1001},
        {"reason": "a\x00b"},
        {"reason": "a\u202eb"},
        {"content_hash": None},
        {"content_hash": ""},
        {"content_hash": "x" * 81},
    ],
)
def test_a_bad_body_is_refused(
    world: World, order: Proposal, verb: str, changes: dict[str, Any]
) -> None:
    response = decide(verb, order, world.a.users["approver"], **changes)
    assert answer(response) == (400, "invalid_request")
    assert set(response.json()["errors"]) == set(changes)
    assert undecided(order)


@BOTH
def test_every_field_is_required(world: World, order: Proposal, verb: str) -> None:
    approver = world.a.users["approver"]
    whole = body_for(verb, detail(order, approver))
    for name in whole:
        response = post(verb, order.pk, approver, {k: v for k, v in whole.items() if k != name})
        assert answer(response) == (400, "invalid_request")
        assert set(response.json()["errors"]) == {name}
    assert answer(post(verb, order.pk, approver, [])) == (400, "invalid_request")
    assert undecided(order)


# ---- who may decide -----------------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize("role", ["admin", "buyer", "viewer"])
def test_only_an_approver_decides(world: World, order: Proposal, verb: str, role: str) -> None:
    user = world.a.users[role]
    enable_mfa(user)
    expected = "creator" if role == "buyer" else "role"
    assert detail(order, user)[f"{verb}_refusal"] == expected
    assert answer(decide(verb, order, user)) == (403, "permission_denied")
    assert undecided(order)


@BOTH
def test_a_decision_needs_a_fresh_mfa_proof(
    world: World, order: Proposal, verb: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    approver = world.a.users["approver"]
    body = body_for(verb, detail(order, approver))
    url = reverse(f"proposals:proposal-{verb}", args=[order.pk])
    client = World.client_for(approver)
    with monkeypatch.context() as patch:
        at(patch, timezone.now() + 6 * MINUTE)
        assert answer(client.post(url, body, format="json")) == (403, "step_up_required")
    assert undecided(order)
    assert client.post(url, body, format="json").status_code == 200


@BOTH
def test_an_approver_without_mfa_decides_nothing(
    world: World, tenant: Tenant, order: Proposal, verb: str
) -> None:
    other = member(User.objects.create_user("no-mfa@example.com", PASSWORD), tenant, "approver")
    assert answer(decide(verb, order, other.user)) == (403, "step_up_required")
    assert undecided(order)


@BOTH
def test_the_creator_cannot_decide_as_an_approver(
    world: World, tenant: Tenant, order: Proposal, verb: str
) -> None:
    creator = world.a.users["buyer"]
    enable_mfa(creator)
    change_member(creator, role="approver")
    assert detail(order, creator)[f"{verb}_refusal"] == "creator"
    assert answer(decide(verb, order, creator)) == (403, "creator")
    assert undecided(order)


@BOTH
def test_no_editor_can_decide_not_only_the_last(
    world: World, tenant: Tenant, order: Proposal, verb: str
) -> None:
    approver = world.a.users["approver"]
    with tenant_context(tenant):
        line = order.lines.get()
        for actor, quantity in ((approver, Decimal(36)), (world.a.users["admin"], Decimal(24))):
            edit_proposal(order.pk, actor=actor, lines={line.pk: LineEdit(quantity=quantity)})
    assert detail(order, approver)[f"{verb}_refusal"] == "editor"
    assert answer(decide(verb, order, approver)) == (403, "editor")
    assert undecided(order)
    other = member(User.objects.create_user("other@example.com", PASSWORD), tenant, "approver")
    enable_mfa(other.user)
    assert decide(verb, order, other.user).status_code == 200


def test_the_database_refuses_a_decision_by_the_creator_or_an_editor(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    admin, now = world.a.users["admin"], timezone.now()
    with tenant_context(tenant):
        ProposalEdit.objects.create(proposal=order, revision=2, edited_by=admin, edited_at=now)
        common = {"proposal": order, "content_hash": "1:x", "reason": "x"}
        for person in (world.a.users["buyer"], admin):
            with pytest.raises(IntegrityError, match="cannot decide"), transaction.atomic():
                Approval.objects.create(approved_by=person, approved_at=now, **common)
            with pytest.raises(IntegrityError, match="cannot decide"), transaction.atomic():
                Rejection.objects.create(rejected_by=person, rejected_at=now, **common)


@BOTH
def test_the_role_and_the_proof_are_read_again_inside(
    world: World, tenant: Tenant, order: Proposal, verb: str
) -> None:
    """The request may have waited for a lock since its permission checks."""
    approver = world.a.users["approver"]
    with tenant_context(tenant):
        seen: dict[str, Any] = {"reason": "x", "seen_hash": content_hash(order.pk)}
        if verb == "approve":
            seen["seen_revision"] = 1
        run: Callable[..., None] = approve_proposal if verb == "approve" else reject_proposal

        def stale() -> None:
            assert connection.in_atomic_block
            raise RuntimeError("stale")

        with pytest.raises(RuntimeError, match="stale"):
            run(order.pk, actor=approver, check_mfa=stale, **seen)
        for change in ({"role": "viewer"}, {"role": "approver", "is_active": False}):
            change_member(approver, **change)
            with pytest.raises(Refused) as refused:
                run(order.pk, actor=approver, check_mfa=lambda: None, **seen)
            assert refused.value.reason is Refusal.ROLE
    assert undecided(order)


@BOTH
def test_a_proof_that_ends_during_the_wait_does_not_count(
    world: World, order: Proposal, verb: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The endpoint passes the real check into the transaction."""
    approver = world.a.users["approver"]

    def wait(user: User) -> Any:
        MfaCredential.objects.filter(user=user).delete()  # an administrator resets it meanwhile
        return lock_allowed_actions(user)

    monkeypatch.setattr(decisions, "lock_allowed_actions", wait)
    assert answer(decide(verb, order, approver)) == (403, "step_up_required")
    assert undecided(order)


def test_a_proof_that_ends_during_the_wait_for_the_items_does_not_count(
    world: World, order: Proposal, monkeypatch: pytest.MonkeyPatch
) -> None:
    approver = world.a.users["approver"]

    def wait(*_args: Any) -> None:
        MfaCredential.objects.filter(user=approver).delete()

    monkeypatch.setattr(decisions, "lock_active_rows", wait)
    assert answer(decide("approve", order, approver)) == (403, "step_up_required")
    assert undecided(order)


@BOTH
def test_a_wait_that_is_too_long_has_its_own_answer(
    world: World, order: Proposal, verb: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def busy(*_args: Any, **_kwargs: Any) -> None:
        raise decisions.Busy("locked")

    monkeypatch.setattr(decisions, f"{verb}_proposal", busy)
    assert answer(decide(verb, order, world.a.users["approver"])) == (409, "proposal_busy")


@BOTH
def test_another_tenants_proposal_is_like_a_missing_one(
    world: World, order: Proposal, verb: str
) -> None:
    stranger = world.b.users["approver"]
    enable_mfa(stranger)
    body = body_for(verb, detail(order, world.a.users["approver"]))
    foreign, missing = (post(verb, pk, stranger, body) for pk in (order.pk, 10**9))
    assert answer(foreign) == (404, "not_found")
    assert foreign.content == missing.content
    assert undecided(order)


# ---- what is decided ----------------------------------------------------------------------------


@BOTH
def test_contents_that_changed_since_they_were_shown_are_not_decided(
    world: World, tenant: Tenant, order: Proposal, verb: str
) -> None:
    approver = world.a.users["approver"]
    body = body_for(verb, detail(order, approver))
    with tenant_context(tenant):
        line = order.lines.get()
        edit_proposal(
            order.pk, actor=world.a.users["admin"], lines={line.pk: LineEdit(quantity=Decimal(36))}
        )
    assert answer(post(verb, order.pk, approver, body)) == (409, "proposal_changed")
    assert undecided(order)
    assert decide(verb, order, approver).status_code == 200


@BOTH
@pytest.mark.parametrize("state", [s for s in State if s is not State.PROPOSED])
def test_a_proposal_is_decided_once(
    world: World, tenant: Tenant, order: Proposal, verb: str, state: State
) -> None:
    approver = world.a.users["approver"]
    with tenant_context(tenant):
        with pytest.MonkeyPatch.context() as patch:
            if state is State.EXPIRED:
                at(patch, order.expires_at)
            move(world, order, state)
        known = Approval.objects.count(), Rejection.objects.count()
    code = "proposal_expired" if state is State.EXPIRED else "proposal_not_waiting"
    assert detail(order, approver)[f"{verb}_refusal"] == code
    assert answer(decide(verb, order, approver)) == (409, code)
    with tenant_context(tenant):
        order.refresh_from_db()
        assert order.state == state
        assert (Approval.objects.count(), Rejection.objects.count()) == known


@BOTH
def test_an_overdue_proposal_is_not_decided_although_no_job_ran(
    world: World, order: Proposal, verb: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    approver = world.a.users["approver"]
    with monkeypatch.context() as patch:
        at(patch, order.expires_at)
        assert detail(order, approver)[f"{verb}_refusal"] == "proposal_expired"
        assert detail(order, approver)["state"] == "proposed"
        assert answer(decide(verb, order, approver)) == (409, "proposal_expired")
    assert undecided(order)
    with monkeypatch.context() as patch:
        at(patch, order.expires_at - timedelta(microseconds=1))
        assert decide(verb, order, approver).status_code == 200


def test_the_clock_of_the_database_gives_the_same_answer(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ours is behind, so only the trigger sees that the time has passed."""
    approver = world.a.users["approver"]
    with tenant_context(tenant):
        order = a_proposal(world, overdue=True)
        seen = content_hash(order.pk)
        at(monkeypatch, order.expires_at - MINUTE)
        with pytest.raises(Refused) as refused:
            approve_proposal(
                order.pk,
                actor=approver,
                check_mfa=lambda: None,
                reason="x",
                seen_hash=seen,
                seen_revision=1,
            )
        assert refused.value.reason is Refusal.EXPIRED
    assert undecided(order)


# ---- the risk at the moment of the approval -----------------------------------------------------


def test_a_risk_that_grew_is_shown_before_anything_is_approved(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    """A cap that is lowered after the check. The stored "passed" does not count any more."""
    approver = world.a.users["approver"]
    with tenant_context(tenant):
        assert RiskCheck.objects.get(kind="BUDGET_CAP").status == "PASSED"
        cap("59.99")
    first = decide("approve", order, approver)
    assert answer(first) == (409, "risk_changed")
    assert undecided(order)
    shown = detail(order, approver)
    assert (shown["revision"], shown["risk_severity"], shown["risk_checked"]) == (2, "HIGH", True)
    assert (shown["approve_refusal"], shown["reject_refusal"]) == ("high_risk", None)
    checks = {row["kind"]: row for row in get(world, "riskcheck", proposal=order.pk)}
    assert (checks["BUDGET_CAP"]["severity"], checks["BUDGET_CAP"]["revision"]) == ("HIGH", 2)
    with tenant_context(tenant):
        # The earlier outcome stays, and the approver is named for the new one.
        assert RiskCheck.objects.get(kind="BUDGET_CAP", revision=1).status == "PASSED"
        event = AuditEvent.objects.filter(event_type="risk_check.created").latest("id")
        assert (event.actor_id, event.payload["revision"]) == (approver.pk, 2)
        assert not ProposalEdit.objects.exists()
    # Nothing new is stored when they try again.
    assert answer(decide("approve", order, approver)) == (403, "high_risk")
    assert detail(order, approver)["revision"] == 2
    assert undecided(order)


def test_a_risk_that_went_away_is_stored_too(world: World, tenant: Tenant, order: Proposal) -> None:
    approver = world.a.users["approver"]
    with tenant_context(tenant):
        cap("59.99")
    assert answer(decide("approve", order, approver)) == (409, "risk_changed")
    with tenant_context(tenant):
        cap("60.00")
    assert answer(decide("approve", order, approver)) == (409, "risk_changed")
    assert detail(order, approver)["risk_severity"] == "MEDIUM"
    assert decide("approve", order, approver).status_code == 200


def test_an_outcome_that_another_approver_uncovered_must_be_seen(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    """The hash is the same, so only the revision tells that the page is old."""
    approver = world.a.users["approver"]
    old = body_for("approve", detail(order, approver))
    with tenant_context(tenant):
        cap("59.99")
    assert answer(post("approve", order.pk, approver, old)) == (409, "risk_changed")
    with tenant_context(tenant):
        cap(None)
    assert answer(decide("approve", order, approver)) == (409, "risk_changed")
    assert answer(post("approve", order.pk, approver, old)) == (409, "risk_changed")
    assert detail(order, approver)["revision"] == 3
    assert undecided(order)


def test_another_reason_for_the_same_severity_is_shown_first(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    approver = world.a.users["approver"]
    with tenant_context(tenant):
        cap("59.99")
    assert answer(decide("approve", order, approver)) == (409, "risk_changed")
    with tenant_context(tenant), pytest.MonkeyPatch.context() as patch:
        # HIGH as before, but now because the check itself fails.
        patch.setattr("proposals.risk.check_budget", None)
        assert answer(decide("approve", order, approver)) == (409, "risk_changed")
        assert RiskCheck.objects.get(kind="BUDGET_CAP", revision=3).reason == "CHECK_FAILED"


# ---- a high-risk order (FR-F4) -------------------------------------------------------------------


@pytest.fixture
def risky(world: World, tenant: Tenant) -> Proposal:
    """60.00 against a cap of 1.00. Its other checks are not HIGH."""
    enable_mfa(world.a.users["approver"])
    with tenant_context(tenant):
        cap("1.00")
        return a_proposal(world)


@pytest.fixture
def elevated(world: World) -> User:
    approver = world.a.users["approver"]
    change_member(approver, can_approve_risky=True)
    return approver


def justify(order: Proposal, user: User, text: Any = "The feast week", **changes: Any) -> Any:
    """The approval of a high-risk order by somebody who just read it."""
    shown = detail(order, user)
    body = {"content_hash": shown["content_hash"], "revision": shown["revision"]}
    return post("approve", order.pk, user, {**body, "justification": text, **changes})


def test_an_approver_with_the_permission_approves_a_high_risk_order_with_a_justification(
    world: World, tenant: Tenant, risky: Proposal, elevated: User
) -> None:
    shown = detail(risky, elevated)
    assert (shown["risk_severity"], shown["approve_refusal"]) == ("HIGH", None)
    response = justify(risky, elevated, "  The feast\nweek ")
    assert response.status_code == 200, response.content
    body = response.json()
    given = {name: body["approval"][name] for name in ("reason", "justification", "revision")}
    assert body["state"] == "approved"
    assert given == {"reason": "", "justification": "The feast\nweek", "revision": 1}
    assert body["approval"]["risk_severity"] == "HIGH"
    with tenant_context(tenant):
        approval = Approval.objects.get()
        event = AuditEvent.objects.get(event_type="proposal.approved")
        assert event.actor_id == elevated.pk
        assert event.payload == {
            "from": "proposed",
            "to": "approved",
            "justification": "The feast\nweek",
            "approval": approval.pk,
            "content_hash": approval.content_hash,
            "revision": 1,
            "risk_severity": "HIGH",
        }


def test_an_approver_without_the_permission_can_only_reject_a_high_risk_order(
    world: World, risky: Proposal
) -> None:
    approver = world.a.users["approver"]
    shown = detail(risky, approver)
    assert (shown["approve_refusal"], shown["reject_refusal"]) == ("high_risk", None)
    assert answer(justify(risky, approver)) == (403, "high_risk")
    assert answer(decide("approve", risky, approver)) == (403, "high_risk")
    assert undecided(risky)
    assert decide("reject", risky, approver).status_code == 200


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"justification": None}, "justification"),
        ({"justification": " \n "}, "justification"),
        ({"justification": "x" * 1001}, "justification"),
        ({"justification": "a\u202eb"}, "justification"),
        ({"reason": "Needed"}, "reason"),  # both
    ],
)
def test_a_high_risk_order_needs_a_justification_and_nothing_else(
    risky: Proposal, elevated: User, changes: dict[str, Any], field: str
) -> None:
    response = justify(risky, elevated, **changes)
    assert answer(response) == (400, "invalid_request")
    assert set(response.json()["errors"]) == {field}
    assert undecided(risky)


def test_a_reason_does_not_approve_a_high_risk_order(risky: Proposal, elevated: User) -> None:
    response = decide("approve", risky, elevated)
    assert answer(response) == (400, "invalid_request")
    assert set(response.json()["errors"]) == {"justification"}
    assert undecided(risky)


def test_an_order_that_is_not_high_risk_takes_a_reason_only(
    order: Proposal, elevated: User
) -> None:
    for changes, field in (({}, "reason"), ({"reason": "Needed"}, "justification")):
        response = justify(order, elevated, **changes)
        assert answer(response) == (400, "invalid_request")
        assert set(response.json()["errors"]) == {field}
    assert undecided(order)
    response = decide("approve", order, elevated)
    assert response.json()["approval"]["justification"] == ""


def test_the_longest_justification_fits_in_the_audit_log(risky: Proposal, elevated: User) -> None:
    assert justify(risky, elevated, "\U0001f4e6" * 1000).status_code == 200


def test_the_answers_about_the_justification_are_in_both_languages(
    risky: Proposal, elevated: User
) -> None:
    body = body_for("approve", detail(risky, elevated))
    texts = [
        post("approve", risky.pk, elevated, body, language).json()["errors"]["justification"][0]
        for language in ("en", "es")
    ]
    assert [text["message"] for text in texts] == [
        "This order is high risk. To approve it you must write a justification.",
        "Este pedido es de alto riesgo. Para aprobarlo debe escribir una justificación.",
    ]


def test_an_edit_voids_a_justified_approval_and_the_next_one_needs_its_own(
    world: World, tenant: Tenant, risky: Proposal, elevated: User
) -> None:
    assert justify(risky, elevated).status_code == 200
    with tenant_context(tenant):
        line = risky.lines.get()
        edit_proposal(
            risky.pk, actor=world.a.users["admin"], lines={line.pk: LineEdit(quantity=Decimal(36))}
        )
    shown = detail(risky, elevated)
    assert (shown["state"], shown["approval"]["justification"]) == ("proposed", "The feast week")
    assert shown["approval"]["voided_at"] is not None
    assert answer(decide("approve", risky, elevated)) == (400, "invalid_request")
    assert justify(risky, elevated, "More guests").json()["approval"]["revision"] == 2


def test_a_justified_order_can_be_cancelled(
    world: World, tenant: Tenant, risky: Proposal, elevated: User
) -> None:
    assert justify(risky, elevated).status_code == 200
    admin = world.a.users["admin"]
    enable_mfa(admin)
    shown = detail(risky, admin)
    body = {
        "reason": "No longer needed",
        "content_hash": shown["content_hash"],
        "state": "approved",
    }
    response = post("cancel", risky.pk, admin, body)
    assert response.status_code == 200, response.content
    approval = response.json()["approval"]
    assert (approval["justification"], approval["voided_at"] is None) == ("The feast week", False)


def test_the_permission_does_not_replace_the_other_rules(
    world: World, tenant: Tenant, risky: Proposal, elevated: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        body = {**body_for("approve", detail(risky, elevated)), "justification": "x"}
        del body["reason"]
        client = World.client_for(elevated)
        at(patch, timezone.now() + 6 * MINUTE)
        url = reverse("proposals:proposal-approve", args=[risky.pk])
        assert answer(client.post(url, body, format="json")) == (403, "step_up_required")
    with tenant_context(tenant):
        line = risky.lines.get()
        edit_proposal(risky.pk, actor=elevated, lines={line.pk: LineEdit(quantity=Decimal(36))})
    assert detail(risky, elevated)["approve_refusal"] == "editor"
    assert answer(justify(risky, elevated)) == (403, "editor")
    creator = world.a.users["buyer"]
    enable_mfa(creator)
    change_member(creator, role="approver", can_approve_risky=True)
    assert answer(justify(risky, creator)) == (403, "creator")
    assert undecided(risky)


def test_the_permission_is_read_again_inside(
    tenant: Tenant, risky: Proposal, elevated: User
) -> None:
    """An admin takes it away while the request waits."""
    seen = detail(risky, elevated)["content_hash"]
    change_member(elevated, can_approve_risky=False)
    with tenant_context(tenant), pytest.raises(Refused) as refused:
        approve_proposal(
            risky.pk,
            actor=elevated,
            check_mfa=lambda: None,
            justification="x",
            seen_hash=seen,
            seen_revision=1,
        )
    assert refused.value.reason is Refusal.HIGH_RISK
    assert undecided(risky)


def test_other_numbers_of_a_high_check_are_shown_before_a_justification_counts(
    world: World, tenant: Tenant, risky: Proposal, elevated: User
) -> None:
    """Over the cap before and after, by much more now."""
    with tenant_context(tenant):
        cap("0.50")
    assert answer(justify(risky, elevated)) == (409, "risk_changed")
    assert undecided(risky)
    checks = {row["kind"]: row for row in get(world, "riskcheck", proposal=risky.pk)}
    assert checks["BUDGET_CAP"]["numbers"]["budgets"][0]["cap"] == "0.50"
    response = justify(risky, elevated)
    assert response.status_code == 200, response.content
    assert response.json()["approval"]["revision"] == 2


def test_the_same_numbers_do_not_ask_for_another_look(
    world: World, tenant: Tenant, risky: Proposal, elevated: User
) -> None:
    """Stored numbers are JSON, and compare equal with new ones: decimals, dates and lists."""
    with tenant_context(tenant):
        item, other = Item.objects.get(sku="A"), Supplier.objects.create(name="Other")
        day = timezone.now().date() - timedelta(days=30)
        for _ in range(3):
            Purchase.objects.create(
                supplier=other,
                item=item,
                location=Location.objects.get(is_default=True),
                ordered_date=day,
                received_date=day,
                quantity=5,
                unit_cost=1,
            )
    assert answer(justify(risky, elevated)) == (409, "risk_changed")
    rows = get(world, "riskcheck", proposal=risky.pk, severity="HIGH")
    assert {row["kind"] for row in rows} == {"UNIT_PRICE", "NEW_SUPPLIER", "BUDGET_CAP"}
    response = justify(risky, elevated)
    assert response.status_code == 200, response.content
    assert response.json()["approval"]["revision"] == 2


def test_other_numbers_of_a_check_that_is_not_high_do_not_stop_an_approval(
    world: World, tenant: Tenant
) -> None:
    approver = world.a.users["approver"]
    enable_mfa(approver)
    with tenant_context(tenant):
        cap("100.00")
        order = a_proposal(world)
        cap("200.00")
    assert decide("approve", order, approver).status_code == 200


def test_an_order_whose_high_risk_is_gone_takes_the_normal_path_once_seen(
    world: World, tenant: Tenant, risky: Proposal
) -> None:
    """Owner decision 2026-12-28: the approver sees that it was high risk and why, and a normal
    approval is enough."""
    approver = world.a.users["approver"]
    assert detail(risky, approver)["earlier_high_risks"] == []  # it is high risk now
    with tenant_context(tenant):
        cap(None)
    assert answer(decide("approve", risky, approver)) == (409, "risk_changed")
    (was,) = detail(risky, approver)["earlier_high_risks"]
    with tenant_context(tenant):
        checks = RiskCheck.objects.filter(kind="BUDGET_CAP")
        before, after = checks.get(revision=1), checks.get(revision=2)
        assert datetime.fromisoformat(was.pop("found_at")) == before.created_at
        cleared = datetime.fromisoformat(was.pop("cleared_at"))
        assert before.created_at < cleared <= after.created_at
    assert was == {
        "id": before.pk,
        "kind": "BUDGET_CAP",
        "item_name": None,
        "message": risk_message(before.reason, before.numbers),
        "edited_by": None,
    }
    assert "60 of 1)" in was["message"]
    response = decide("approve", risky, approver)
    assert response.status_code == 200, response.content
    approval = response.json()["approval"]
    assert (approval["revision"], approval["risk_severity"]) == (2, "MEDIUM")
    assert len(response.json()["earlier_high_risks"]) == 1  # also afterwards
    with tenant_context(tenant):
        assert RiskCheck.objects.get(kind="BUDGET_CAP", revision=1).severity == "HIGH"


def test_an_earlier_high_risk_is_shown_once_and_only_while_none_is_left(
    world: World, tenant: Tenant, risky: Proposal
) -> None:
    approver = world.a.users["approver"]

    def look_again(amount: str | None) -> list[dict[str, Any]]:
        with tenant_context(tenant):
            cap(amount)
        assert answer(decide("approve", risky, approver)) == (409, "risk_changed")
        shown: list[dict[str, Any]] = detail(risky, approver)["earlier_high_risks"]
        return shown

    def found(revision: int) -> datetime:
        with tenant_context(tenant):
            check: RiskCheck = RiskCheck.objects.get(kind="BUDGET_CAP", revision=revision)
            return check.created_at

    assert look_again("2.00") == []  # high for other numbers
    (was,) = look_again(None)
    assert "60 of 2)" in was["message"]
    assert datetime.fromisoformat(was["found_at"]) == found(1)  # since then, not since revision 2
    assert look_again("3.00") == []  # high again
    (was,) = look_again(None)
    assert datetime.fromisoformat(was["found_at"]) == found(4)  # it had gone in between
    with tenant_context(tenant):
        # The last time that it was high counts, with its numbers.
        last = RiskCheck.objects.get(kind="BUDGET_CAP", revision=4)
        assert was["message"] == risk_message(last.reason, last.numbers)
        assert "60 of 3)" in was["message"]
    with_viewer = detail(risky, world.a.users["viewer"])
    assert with_viewer["earlier_high_risks"] == [was]
    with tenant_context(tenant):
        read = with_risk(Proposal.objects.all()).get(pk=risky.pk)
        assert len(earlier_high_risks(read)) == 1
    with tenant_context(world.b.tenant):
        assert earlier_high_risks(read) == []  # nothing of another organisation


def test_an_order_that_was_never_high_risk_has_no_earlier_flag(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    approver = world.a.users["approver"]
    with tenant_context(tenant):
        checks = RiskCheck.objects.filter(proposal=order)
        assert not checks.filter(severity="HIGH").exists()
        line = order.lines.first()
        assert line is not None
        edit_proposal(order.pk, actor=approver, lines={line.pk: LineEdit(quantity=Decimal(36))})
    assert detail(order, approver)["revision"] == 2
    assert detail(order, approver)["earlier_high_risks"] == []


@pytest.mark.parametrize(
    "wrong",
    [
        {"risk_severity": "HIGH", "revision": 1, "reason": "x"},
        {"risk_severity": "HIGH", "revision": 1, "reason": "x", "justification": "x"},
        {"risk_severity": "HIGH", "revision": 1, "reason": ""},
        {"risk_severity": "HIGH", "revision": None, "reason": "", "justification": "x"},
        {"risk_severity": "MEDIUM", "revision": 1, "reason": "", "justification": "x"},
        {"risk_severity": "MEDIUM", "revision": None, "reason": "x"},
        {"risk_severity": None, "revision": 1, "reason": "", "justification": "x"},
        {"risk_severity": None, "revision": 1, "reason": ""},
        {"risk_severity": "LOW", "revision": 1, "reason": "x"},
    ],
)
def test_the_database_refuses_an_approval_with_the_wrong_text(
    tenant: Tenant, risky: Proposal, elevated: User, wrong: dict[str, Any]
) -> None:
    with (
        tenant_context(tenant),
        pytest.raises(IntegrityError, match="approval_high_risk_justified"),
        transaction.atomic(),
    ):
        Approval.objects.create(
            proposal=risky,
            content_hash="1:x",
            approved_by=elevated,
            approved_at=timezone.now(),
            **wrong,
        )


def test_a_justification_never_changes(tenant: Tenant, risky: Proposal, elevated: User) -> None:
    assert justify(risky, elevated).status_code == 200
    for change in ("justification = 'other'", "revision = 9", "risk_severity = NULL"):
        with (
            tenant_context(tenant),
            pytest.raises(IntegrityError, match="an approval never changes"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(f"UPDATE proposals_approval SET {change}")  # noqa: S608
    migration = import_module("proposals.migrations.0010_justification")
    state = MigrationLoader(connection).project_state(("proposals", "0010_justification"))
    with pytest.raises(RuntimeError, match="Refusing to reverse"):
        migration.refuse_to_lose_records(state.apps, None)


# ---- checks that are missing or fail -------------------------------------------------------------


def test_a_proposal_without_every_check_gets_them_first(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One from before a new kind of check existed."""
    approver = world.a.users["approver"]
    enable_mfa(approver)
    with tenant_context(tenant):
        with monkeypatch.context() as patch:
            patch.setattr("proposals.services.check_proposals", lambda *_args: None)
            order = a_proposal(world)
    assert answer(decide("approve", order, approver)) == (409, "risk_changed")
    shown = detail(order, approver)
    assert (shown["risk_checked"], shown["risk_severity"]) == (True, "MEDIUM")
    assert decide("approve", order, approver).status_code == 200


def test_a_check_that_fails_at_the_approval_is_high(
    world: World, tenant: Tenant, order: Proposal, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("proposals.risk.check_budget", broken)
    approver = world.a.users["approver"]
    assert answer(decide("approve", order, approver)) == (409, "risk_changed")
    assert answer(decide("approve", order, approver)) == (403, "high_risk")
    with tenant_context(tenant):
        assert risk_severity(with_risk(Proposal.objects.all()).get()) == "HIGH"
    assert undecided(order)
    # As with any other high risk, the stricter path is open (FR-E3).
    change_member(approver, can_approve_risky=True)
    assert justify(order, approver).status_code == 200


# ---- a supplier, an item or a part that was deactivated ------------------------------------------


@pytest.mark.parametrize("model", [Supplier, Item, SupplierPart])
def test_an_order_with_something_deactivated_is_not_approved(
    world: World, tenant: Tenant, order: Proposal, model: Any
) -> None:
    approver = world.a.users["approver"]
    with tenant_context(tenant):
        model.objects.update(is_active=False)
    shown = detail(order, approver)
    assert (shown["approve_refusal"], shown["reject_refusal"]) == ("proposal_inactive", None)
    assert answer(decide("approve", order, approver)) == (409, "proposal_inactive")
    assert undecided(order)
    assert detail(order, approver)["revision"] == 1
    with tenant_context(tenant):
        model.objects.update(is_active=True)
    assert detail(order, approver)["approve_refusal"] is None
    assert decide("approve", order, approver).status_code == 200


def test_an_order_with_something_deactivated_can_be_rejected(
    world: World, tenant: Tenant, order: Proposal
) -> None:
    with tenant_context(tenant):
        Supplier.objects.update(is_active=False)
    assert decide("reject", order, world.a.users["approver"]).status_code == 200


def test_something_deactivated_that_is_not_ordered_does_not_matter(
    world: World, tenant: Tenant
) -> None:
    """The item of a removed line, another item, and another supplier of the ordered item."""
    approver = world.a.users["approver"]
    enable_mfa(approver)
    with tenant_context(tenant):
        removed = make_item("B")
        order = a_proposal(world)
        line = order.lines.get(item=removed)
        edit_proposal(order.pk, actor=world.a.users["admin"], remove=[line.pk])
        part(Item.objects.get(sku="A"), "Other")
        other = make_item("C")
        SupplierPart.objects.filter(supplier__name="Other").update(is_active=False)
        Supplier.objects.filter(name="Other").update(is_active=False)
        Item.objects.filter(pk__in=[removed.pk, other.pk]).update(is_active=False)
        SupplierPart.objects.filter(item=removed).update(is_active=False)
    assert detail(order, approver)["approve_refusal"] is None
    assert decide("approve", order, approver).status_code == 200


# ---- answers and records ------------------------------------------------------------------------


def test_the_refusals_are_in_both_languages(world: World, tenant: Tenant, order: Proposal) -> None:
    creator = world.a.users["buyer"]
    enable_mfa(creator)
    change_member(creator, role="approver")
    body = body_for("reject", detail(order, creator))
    texts = [
        post("reject", order.pk, creator, body, language).json()["detail"]
        for language in ("en", "es")
    ]
    assert texts == [
        "You created this proposal, so you cannot approve or reject it.",
        "Usted creó esta propuesta, así que no puede aprobarla ni rechazarla.",
    ]


def test_the_list_says_which_ones_the_reader_created(world: World, order: Proposal) -> None:
    for role, expected in (("buyer", True), ("approver", False)):
        client = World.client_for(world.a.users[role])
        (row,) = client.get(reverse("proposals:proposal-list")).json()["results"]
        assert row["created_by_me"] is expected


@pytest.mark.parametrize("role", ["viewer", "buyer", "approver", "admin"])
def test_every_member_sees_who_the_people_of_a_proposal_are(
    world: World, tenant: Tenant, order: Proposal, role: str
) -> None:
    buyer, approver = world.a.users["buyer"], world.a.users["approver"]
    with tenant_context(tenant):
        approve_now(order, approver)
        change = {order.lines.get().pk: LineEdit(quantity=Decimal(36))}
        edit_proposal(order.pk, actor=buyer, lines=change)
    assert decide("reject", order, approver).status_code == 200

    body = detail(order, world.a.users[role])
    people = {
        "created_by": (body["created_by"], buyer),
        "editor": (body["editors"][0], buyer),
        "approved_by": (body["approval"]["approved_by"], approver),
        "voided_by": (body["approval"]["voided_by"], buyer),
        "rejected_by": (body["rejection"]["rejected_by"], approver),
    }
    for name, (shown, user) in people.items():
        assert shown == {"id": user.pk, "email": user.email}, name


def test_a_rejection_never_changes(world: World, tenant: Tenant, order: Proposal) -> None:
    assert decide("reject", order, world.a.users["approver"]).status_code == 200
    with tenant_context(tenant):
        rejection = Rejection.objects.get()
        rejection.reason = "other"
        for write in (
            rejection.save,
            rejection.delete,
            Rejection.objects.all().delete,
            lambda: Rejection.objects.update(reason="other"),
        ):
            with pytest.raises(DirectWriteForbidden):
                write()
        with pytest.raises(IntegrityError, match="never change"), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("UPDATE proposals_rejection SET reason = 'other'")
    apps = MigrationLoader(connection).project_state(("proposals", "0008_decisions")).apps
    migration = import_module("proposals.migrations.0008_decisions")
    with pytest.raises(RuntimeError, match="Refusing to reverse"):
        migration.refuse_to_lose_records(apps, None)


# ---- at the same time ---------------------------------------------------------------------------


@POSTGRES
def test_two_people_at_once_and_a_tenant_that_stays_locked(
    transactional_audit_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = Tenant.objects.create(name="Race", slug="race")
    people = [
        member(User.objects.create_user(f"{name}@example.com", PASSWORD), tenant, role).user
        for name, role in (("buyer", "buyer"), ("one", "approver"), ("two", "approver"))
    ]
    with tenant_context(tenant):
        forecast_run(people[0])
        make_item("A")
        services.generate(people[0])
        order = Proposal.objects.get()
        seen = content_hash(order.pk)
    results: list[object] = []

    def run(verb: str, actor: User) -> None:
        common: dict[str, Any] = {
            "actor": actor,
            "check_mfa": lambda: None,
            "reason": "x",
            "seen_hash": seen,
        }
        try:
            with tenant_context(tenant):
                if verb == "approve":
                    approve_proposal(order.pk, seen_revision=1, **common)
                else:
                    reject_proposal(order.pk, **common)
            results.append(verb)
        except Exception as exc:  # noqa: BLE001 (checked below)
            results.append(exc)
        finally:
            connection.close()

    # A generation or another approval holds the tenant for too long.
    with monkeypatch.context() as patch, tenant_context(tenant), transaction.atomic():
        patch.setattr(decisions, "LOCK_TIMEOUT", 200)
        Tenant.objects.select_for_update(no_key=True).get(pk=tenant.pk)
        thread = threading.Thread(target=run, args=("approve", people[1]))
        thread.start()
        thread.join(20)
    assert [type(result) for result in results] == [decisions.Busy]
    results.clear()

    threads = [
        threading.Thread(target=run, args=args)
        for args in (("approve", people[1]), ("reject", people[2]))
    ]
    with tenant_context(tenant), transaction.atomic():
        Proposal.objects.select_for_update().get(pk=order.pk)
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(0.5)
            assert thread.is_alive()  # both wait for the proposal
    for thread in threads:
        thread.join(20)
    (won,) = [result for result in results if isinstance(result, str)]
    (lost,) = [result for result in results if not isinstance(result, str)]
    assert isinstance(lost, Refused) and lost.reason is Refusal.DECIDED
    with tenant_context(tenant):
        order.refresh_from_db()
        assert order.state == {"approve": "approved", "reject": "rejected"}[won]
        assert Approval.objects.count() + Rejection.objects.count() == 1


@POSTGRES
def test_two_approvals_at_once_cannot_pass_one_cap_together(transactional_audit_db: None) -> None:
    """The cap is lowered after the checks. Each order fits in it alone, and not with the other."""
    tenant = Tenant.objects.create(name="Race", slug="race")
    buyer, one, two = [
        member(User.objects.create_user(f"{name}@example.com", PASSWORD), tenant, role).user
        for name, role in (("buyer", "buyer"), ("one", "approver"), ("two", "approver"))
    ]
    with tenant_context(tenant):
        forecast_run(buyer)
        make_item("A")
        part(make_item("B", parts=False), "Other")
        services.generate(buyer)
        seen = {pk: content_hash(pk) for pk in Proposal.objects.values_list("pk", flat=True)}
        assert len(seen) == 2
        cap("100.00")
    start = threading.Barrier(2)
    results: list[object] = []

    def run(pk: int, actor: User) -> None:
        try:
            start.wait(20)
            with tenant_context(tenant):
                approve_proposal(
                    pk,
                    actor=actor,
                    check_mfa=lambda: None,
                    reason="x",
                    seen_hash=seen[pk],
                    seen_revision=1,
                )
            results.append("approved")
        except Exception as exc:  # noqa: BLE001 (checked below)
            results.append(exc)
        finally:
            connection.close()

    threads = [
        threading.Thread(target=run, args=args) for args in zip(seen, (one, two), strict=True)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert [type(result) for result in results] == [decisions.RiskChanged] * 2
    with tenant_context(tenant):
        assert not Approval.objects.exists()


@POSTGRES
@pytest.mark.parametrize("model", [Supplier, Item, SupplierPart])
def test_an_approval_waits_for_a_deactivation_and_then_sees_it(
    transactional_audit_db: None, model: Any
) -> None:
    tenant = Tenant.objects.create(name="Race", slug="race")
    buyer, approver = [
        member(User.objects.create_user(f"{role}@example.com", PASSWORD), tenant, role).user
        for role in ("buyer", "approver")
    ]
    with tenant_context(tenant):
        forecast_run(buyer)
        make_item("A")
        services.generate(buyer)
        order = Proposal.objects.get()
        seen = content_hash(order.pk)
    results: list[object] = []

    def run() -> None:
        try:
            with tenant_context(tenant):
                approve_proposal(
                    order.pk,
                    actor=approver,
                    check_mfa=lambda: None,
                    reason="x",
                    seen_hash=seen,
                    seen_revision=1,
                )
            results.append("approved")
        except Exception as exc:  # noqa: BLE001 (checked below)
            results.append(exc)
        finally:
            connection.close()

    thread = threading.Thread(target=run)
    with tenant_context(tenant), transaction.atomic():
        model.objects.update(is_active=False)
        thread.start()
        thread.join(1)
        assert thread.is_alive()  # the approval waits for the row
    thread.join(20)
    (result,) = results
    assert isinstance(result, Refused) and result.reason is Refusal.INACTIVE
    with tenant_context(tenant):
        assert not Approval.objects.exists()
