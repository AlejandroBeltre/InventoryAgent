"""The approval integrity suite (S5-10, NFR-3, AC-2): nobody gets round the rules of an approval.

`make test-approval` runs this file together with the files below, and CI does so in a check of its
own. A file that is missing, a test that fails and a database without the real triggers all fail it.

    who approves (creator, editors, role, MFA)   here, and test_proposal_decisions.py
    an edit voids the approval                   here, and test_proposal_approvals.py
    an expired proposal cannot be approved       here, and test_proposal_expiry.py
    every illegal move between two states        test_proposal_states.py, and here by endpoint
    the stricter approval of a high-risk order   here, and test_proposal_decisions.py
    cancelling what was approved                 test_proposal_cancel.py

Every attempt below starts from an approval that would succeed, and breaks one rule.
"""

from __future__ import annotations

import os
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from accounts.models import MfaCredential, User
from audit.models import AuditEvent
from catalog.models import Item, Supplier
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from policies.models import RiskSettings
from proposals import decisions, services
from proposals.contents import content_hash
from proposals.decisions import approve_proposal, cancel_proposal, reject_proposal
from proposals.edits import LineEdit, edit_proposal
from proposals.expiry import expire_overdue
from proposals.models import Approval, Cancellation, Proposal, RiskCheck, State
from proposals.states import ApprovalMismatch, IllegalTransition, change_state
from tenants.context import tenant_context
from tenants.models import Tenant

from tests.dates import today
from tests.harness.registry import view_target
from tests.harness.routes import enumerate_routes
from tests.harness.world import PASSWORD, World
from tests.membership_helpers import member
from tests.mfa_helpers import enable_mfa
from tests.test_proposal_decisions import (
    POSTGRES,
    answer,
    body_for,
    cap,
    change_member,
    detail,
    post,
)
from tests.test_proposal_expiry import at
from tests.test_proposal_states import a_proposal, approve_now, order_now, raw_state
from tests.test_proposals import forecast_run, make_item, tenant
from tests.test_risk_checks import bought

__all__ = ["tenant"]  # the fixture

MINUTE = timedelta(minutes=1)


def test_the_suite_runs_where_every_rule_exists() -> None:
    """SQLite lacks the row locks and the triggers at the end of a transaction, so tests are skipped
    there. In CI that would look like a pass."""
    if os.environ.get("CI"):
        assert connection.vendor == "postgresql"


# ---- one broken rule at a time ------------------------------------------------------------------


@dataclass
class Attempt:
    """An approval that is about to be sent. As it is, it succeeds."""

    world: World
    order: Proposal
    user: User
    high_risk: bool
    patch: pytest.MonkeyPatch
    body: dict[str, Any] = field(default_factory=dict)

    def read(self) -> None:
        """What the person sees now, and the text that such an order takes."""
        self.body = body_for("approve", detail(self.order, self.user))
        if self.high_risk:
            self.body["justification"] = self.body.pop("reason")

    def send(self) -> Any:
        return post("approve", self.order.pk, self.user, self.body)

    def become(self, user: User, *, role: str = "approver") -> None:
        enable_mfa(user)
        change_member(user, role=role, can_approve_risky=self.high_risk and role == "approver")
        self.user = user

    def edit(self, user: User, quantity: int = 36) -> None:
        with tenant_context(self.order.tenant):
            line = self.order.lines.get()
            changes = {line.pk: LineEdit(quantity=Decimal(quantity))}
            edit_proposal(self.order.pk, actor=user, lines=changes)

    def assert_nothing_was_approved(self) -> None:
        with tenant_context(self.order.tenant):
            self.order.refresh_from_db()
            assert self.order.state in (State.PROPOSED, State.EXPIRED)
            assert not Approval.objects.exists()
            assert not AuditEvent.objects.filter(event_type="proposal.approved").exists()


@pytest.fixture(params=[False, True], ids=["normal", "high-risk"])
def attempt(
    request: pytest.FixtureRequest, world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> Attempt:
    """60.00 from Main, made by the buyer. A cap of 1.00 makes it high risk."""
    approver = world.a.users["approver"]
    with tenant_context(tenant):
        if request.param:
            cap("1.00")
        order = a_proposal(world)
    made = Attempt(world, order, approver, request.param, monkeypatch)
    made.become(approver)
    made.read()
    return made


def creator(a: Attempt) -> None:
    a.become(a.world.a.users["buyer"])
    a.read()


def editor(a: Attempt) -> None:
    a.edit(a.user)
    a.read()


def earlier_editor(a: Attempt) -> None:
    a.edit(a.user)
    a.edit(a.world.a.users["admin"], 24)  # the contents are the first ones again
    a.read()


def admin(a: Attempt) -> None:
    a.become(a.world.a.users["admin"], role="admin")


def viewer(a: Attempt) -> None:
    a.become(a.world.a.users["viewer"], role="viewer")


def demoted(a: Attempt) -> None:
    change_member(a.user, role="buyer", can_approve_risky=False)


def inactive_member(a: Attempt) -> None:
    change_member(a.user, is_active=False)


def other_tenant(a: Attempt) -> None:
    a.become(a.world.b.users["approver"])


def no_mfa(a: Attempt) -> None:
    MfaCredential.objects.filter(user=a.user).delete()


def overdue(a: Attempt) -> None:
    at(a.patch, a.order.expires_at)


def expired(a: Attempt) -> None:
    at(a.patch, a.order.expires_at)
    with tenant_context(a.order.tenant):
        assert expire_overdue() == 1


def old_contents(a: Attempt) -> None:
    a.edit(a.world.a.users["admin"])


def old_risk(a: Attempt) -> None:
    a.body["revision"] += 1


def risk_grew(a: Attempt) -> None:
    with tenant_context(a.order.tenant):
        cap("0.50")


def inactive_supplier(a: Attempt) -> None:
    with tenant_context(a.order.tenant):
        Supplier.objects.update(is_active=False)


def wrong_text(a: Attempt) -> None:
    given, other = ("justification", "reason") if a.high_risk else ("reason", "justification")
    a.body[other] = a.body.pop(given)


def no_text(a: Attempt) -> None:
    del a.body["justification" if a.high_risk else "reason"]


@pytest.mark.parametrize(
    ("break_rule", "expected"),
    [
        (creator, (403, "creator")),
        (editor, (403, "editor")),
        (earlier_editor, (403, "editor")),
        (admin, (403, "permission_denied")),
        (viewer, (403, "permission_denied")),
        (demoted, (403, "permission_denied")),
        (inactive_member, (403, "permission_denied")),
        (other_tenant, (404, "not_found")),
        (no_mfa, (403, "step_up_required")),
        (overdue, (409, "proposal_expired")),
        (expired, (409, "proposal_expired")),
        (old_contents, (409, "proposal_changed")),
        (old_risk, (409, "risk_changed")),
        (risk_grew, (409, "risk_changed")),
        (inactive_supplier, (409, "proposal_inactive")),
        (wrong_text, (400, "invalid_request")),
        (no_text, (400, "invalid_request")),
    ],
)
def test_an_approval_with_one_broken_rule_is_refused(
    attempt: Attempt, break_rule: Callable[[Attempt], None], expected: tuple[int, str]
) -> None:
    break_rule(attempt)
    response = attempt.send()
    assert answer(response) == expected
    if expected[0] == 400:  # the text that such an order needs. Without any, a reason is asked for.
        needed = "justification" if attempt.high_risk and break_rule is wrong_text else "reason"
        assert set(response.json()["errors"]) == {needed}
    attempt.assert_nothing_was_approved()


def test_the_same_attempt_succeeds_when_no_rule_is_broken(attempt: Attempt) -> None:
    """Otherwise the refusals above could have any other cause."""
    response = attempt.send()
    assert (response.status_code, response.json()["state"]) == (200, "approved")


def test_an_old_mfa_proof_does_not_approve(attempt: Attempt) -> None:
    client = World.client_for(attempt.user)  # logged in now
    url = reverse("proposals:proposal-approve", args=[attempt.order.pk])
    with attempt.patch.context() as patch:
        at(patch, timezone.now() + 6 * MINUTE)
        response = client.post(url, attempt.body, format="json")
    assert answer(response) == (403, "step_up_required")
    attempt.assert_nothing_was_approved()


def test_a_high_risk_order_needs_the_permission(attempt: Attempt) -> None:
    """And an order that is not high risk does not."""
    change_member(attempt.user, can_approve_risky=False)
    response = attempt.send()
    if attempt.high_risk:
        assert answer(response) == (403, "high_risk")
        attempt.assert_nothing_was_approved()
    else:
        assert response.status_code == 200


# ---- the only ways in ---------------------------------------------------------------------------


def test_every_endpoint_that_writes_is_listed() -> None:
    """A new one belongs here only with its refusals tested, by state in the next test too."""
    writes = {
        (route.name, method)
        for route in enumerate_routes("config.urls")
        if view_target(route.callback).startswith("proposals.")
        for method in getattr(route.callback, "actions", None) or {"not a viewset": ""}
        if method not in ("get", "head", "options")
    }
    assert writes == {
        ("proposals:proposalrun-list", "post"),
        ("proposals:proposal-approve", "post"),
        ("proposals:proposal-reject", "post"),
        ("proposals:proposal-cancel", "post"),
        ("proposals:proposal-edit", "post"),  # test_proposal_edit.py
        ("proposals:proposal-mark-ordered", "post"),
    }


VERBS = ("approve", "reject", "cancel", "mark-ordered")


def test_a_proposal_and_its_lines_have_no_other_method(attempt: Attempt) -> None:
    client = World.client_for(attempt.user)
    pk = attempt.order.pk
    urls = [
        reverse("proposals:proposal-list"),
        reverse("proposals:proposal-detail", args=[pk]),
        reverse("proposals:proposalline-list"),
        reverse("proposals:riskcheck-list"),
    ]
    verbs = [reverse(f"proposals:proposal-{v}", args=[pk]) for v in (*VERBS, "edit")]
    tries = [(url, method) for url in urls for method in ("post", "put", "patch", "delete")]
    tries += [(url, method) for url in verbs for method in ("put", "patch", "delete")]
    for url, method in tries:
        response = getattr(client, method)(url, {"state": "approved"}, format="json")
        # Nobody has permission to write a line or a risk check, so those answer before the method.
        refused = 403 if url.endswith(("proposal-lines/", "risk-checks/")) else 405
        assert response.status_code == refused, (method, url)
    attempt.assert_nothing_was_approved()


WAITS = {"proposed"}
APPROVED = {"approved", "ordered"}


@pytest.mark.parametrize("state", State)
@pytest.mark.parametrize(
    ("verb", "role", "allowed", "code"),
    [
        ("approve", "approver", WAITS, "proposal_not_waiting"),
        ("reject", "approver", WAITS, "proposal_not_waiting"),
        ("cancel", "admin", APPROVED, "proposal_not_approved"),
        ("mark-ordered", "admin", {"approved"}, "proposal_not_approved"),
    ],
)
def test_each_decision_in_each_state(
    world: World, tenant: Tenant, state: State, verb: str, role: str, allowed: set[str], code: str
) -> None:
    """By somebody who may decide, and who read the proposal as it is."""
    user = world.a.users[role]
    if role == "approver":
        user = member(User.objects.create_user("two@example.com", PASSWORD), tenant, role).user
    enable_mfa(user)
    with tenant_context(tenant):
        order = a_proposal(world, state)
    shown = detail(order, user)
    body = body_for(verb, shown)
    if verb == "cancel":
        body["state"] = state if state in APPROVED else "approved"
    if verb == "mark-ordered":
        body = {"content_hash": shown["content_hash"], "order_reference": "PO-1"}
    known = AuditEvent.objects.all_tenants().count()
    response = post(verb, order.pk, user, body)
    if state in allowed:
        assert response.status_code == 200, response.content
        return
    if verb in ("approve", "reject") and state is State.EXPIRED:
        code = "proposal_expired"
    if verb == "mark-ordered" and state is State.ORDERED:
        code = "proposal_already_ordered"
    assert answer(response) == (409, code)
    assert detail(order, user) == shown
    assert AuditEvent.objects.all_tenants().count() == known


def test_a_move_that_the_states_refuse_is_answered_and_not_a_crash(
    world: World, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It cannot happen while each decision reads the state under the lock of the proposal."""

    def refuse(proposal_id: int, to: State, **_kwargs: Any) -> None:
        raise IllegalTransition(proposal_id, State.EXPIRED, to)

    monkeypatch.setattr(decisions, "change_state", refuse)
    admin = world.a.users["admin"]
    enable_mfa(admin)
    with tenant_context(tenant):
        order = a_proposal(world, State.APPROVED)
    body = {**body_for("cancel", detail(order, admin)), "state": "approved"}
    assert answer(post("cancel", order.pk, admin, body)) == (409, "proposal_not_approved")
    with tenant_context(tenant):
        assert not Cancellation.objects.exists()


# ---- an edit voids the approval -----------------------------------------------------------------


def test_an_edited_order_has_to_be_approved_again_by_somebody_else(attempt: Attempt) -> None:
    first, tenant = attempt.user, attempt.order.tenant
    assert attempt.send().status_code == 200
    old = dict(attempt.body)
    attempt.edit(first)  # the approver themselves
    with tenant_context(tenant):
        void = Approval.objects.get()
        assert void.voided_at is not None
        with pytest.raises(IllegalTransition):
            change_state(attempt.order.pk, State.ORDERED, actor=first)
        with pytest.raises(ApprovalMismatch):
            change_state(attempt.order.pk, State.APPROVED, actor=first)
        with pytest.raises(IntegrityError, match="an approval never changes"):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE proposals_approval SET voided_at = NULL, voided_by_id = NULL"
                )
    attempt.read()
    assert answer(attempt.send()) == (403, "editor")
    second = member(User.objects.create_user("two@example.com", PASSWORD), tenant, "approver").user
    attempt.become(second)
    attempt.body = old
    assert answer(attempt.send()) == (409, "proposal_changed")
    attempt.read()
    assert attempt.send().status_code == 200
    with tenant_context(tenant):
        assert Approval.objects.get(voided_at__isnull=True).approved_by_id == second.pk


# ---- the locks, and what is read after them -----------------------------------------------------


@POSTGRES
@pytest.mark.parametrize(
    ("verb", "state", "locked"),
    [
        (
            "approve",
            State.PROPOSED,
            ["accounts_membership", "tenants_tenant", "proposals_proposal"]
            + ["catalog_supplierpart", "catalog_item", "catalog_supplier"],
        ),
        ("reject", State.PROPOSED, ["accounts_membership", "proposals_proposal"]),
        (
            "cancel",
            State.APPROVED,
            ["accounts_membership", "tenants_tenant", "proposals_proposal"],
        ),
    ],
)
def test_the_person_is_checked_after_the_last_wait(
    world: World, tenant: Tenant, verb: str, state: State, locked: list[str]
) -> None:
    """A role, an account or an MFA proof that ends while the request waits for a lock does not
    count, and nothing is written before that check."""
    actor = world.a.users["admin" if verb == "cancel" else "approver"]
    with tenant_context(tenant):
        order = a_proposal(world, state)
        seen: dict[str, Any] = {"reason": "x", "seen_hash": content_hash(order.pk)}
        if verb == "approve":
            seen["seen_revision"] = 1
        if verb == "cancel":
            seen["seen_state"] = state
        checks: list[int] = []
        decide: dict[str, Callable[..., None]] = {
            "approve": approve_proposal,
            "reject": reject_proposal,
            "cancel": cancel_proposal,
        }
        with CaptureQueriesContext(connection) as queries:
            decide[verb](
                order.pk, actor=actor, check_mfa=lambda: checks.append(len(queries)), **seen
            )
        sent = [query["sql"] for query in queries]
    first_lock: dict[str, int] = {}
    for position, sql in enumerate(sent):
        if "FOR NO KEY UPDATE" in sql:
            (table,) = re.findall(r'FROM "(\w+)"', sql)[:1]
            first_lock.setdefault(table, position)
    assert list(first_lock) == locked
    assert max(first_lock.values()) < checks[-1]
    assert not [sql for sql in sent[: checks[-1]] if sql.startswith(("INSERT", "UPDATE"))]
    (user_read,) = [i for i, sql in enumerate(sent[: checks[-1]]) if 'FROM "accounts_user"' in sql]
    assert user_read > first_lock["accounts_membership"]


# ---- a high check with the same numbers ---------------------------------------------------------


def split_order(order: Proposal) -> None:
    RiskSettings.objects.update(split_amount="100.00")
    other = Item.objects.create(sku="B", name="b", stock_unit="bag")
    bought(other, "1.0000", quantity="40.010", ordered=today())


def duplicate(order: Proposal) -> None:
    """Two that are equally similar. The engine tests show that their order does not matter."""
    for quantity in (23, 25):
        bought(Item.objects.get(sku="A"), quantity=quantity, ordered=today())


def quantity(order: Proposal) -> None:
    changes = {order.lines.get().pk: LineEdit(quantity=Decimal("999.125"))}
    edit_proposal(order.pk, actor=order.created_by, lines=changes)


@pytest.mark.parametrize(
    ("make_high", "kind"),
    [(split_order, "SPLIT_ORDER"), (duplicate, "DUPLICATE"), (quantity, "QUANTITY")],
)
def test_a_high_check_with_the_same_numbers_does_not_ask_for_another_look(
    world: World, tenant: Tenant, make_high: Callable[[Proposal], None], kind: str
) -> None:
    """Otherwise a justified order could never be approved. The first try stores the numbers, unless
    an edit did."""
    approver = world.a.users["approver"]
    enable_mfa(approver)
    change_member(approver, can_approve_risky=True)
    with tenant_context(tenant):
        order = a_proposal(world)
        make_high(order)

    def send() -> Any:
        body = body_for("approve", detail(order, approver))
        body["justification"] = body.pop("reason")
        return post("approve", order.pk, approver, body)

    if kind != "QUANTITY":
        assert answer(send()) == (409, "risk_changed")
    with tenant_context(tenant):
        order.refresh_from_db()
        assert RiskCheck.objects.get(kind=kind, revision=order.revision).severity == "HIGH"
    response = send()
    assert response.status_code == 200, response.content
    assert response.json()["approval"]["revision"] == 2


# ---- what the database refuses by itself --------------------------------------------------------


def insert(table: str, **values: Any) -> None:
    """Raw SQL, which passes by every check in Python."""
    columns, marks = ", ".join(values), ", ".join(["%s"] * len(values))
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            f"INSERT INTO {table} ({columns}) VALUES ({marks})",  # noqa: S608
            list(values.values()),
        )


def approval_of(order: Proposal, user: User, **changes: Any) -> dict[str, Any]:
    return {
        "tenant_id": order.tenant_id,
        "proposal_id": order.pk,
        "content_hash": "1:x",
        "approved_by_id": user.pk,
        "approved_at": timezone.now(),
        "reason": "x",
        "justification": "",
        "revision": 1,
        "risk_severity": "MEDIUM",
        **changes,
    }


def record_of(kind: str, order: Proposal, user: User, **changes: Any) -> dict[str, Any]:
    """Of a rejection (`rejected`) or a cancellation (`cancelled`)."""
    values = {
        "tenant_id": order.tenant_id,
        "proposal_id": order.pk,
        "content_hash": "1:x",
        f"{kind}_by_id": user.pk,
        f"{kind}_at": timezone.now(),
        "reason": "x",
        **changes,
    }
    return {**values, "cancelled_from": "approved"} if kind == "cancelled" else values


def placement_of(order: Proposal, user: User, **changes: Any) -> dict[str, Any]:
    return {
        "tenant_id": order.tenant_id,
        "proposal_id": order.pk,
        "content_hash": "1:x",
        "order_reference": "PO-1",
        "placed_by_id": user.pk,
        "placed_at": timezone.now(),
        **changes,
    }


def commit() -> None:
    """Run the checks that wait for the end of the transaction."""
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute("SET CONSTRAINTS ALL DEFERRED")


LOWER = "at least the severity of the risk checks"
HIGH = {"risk_severity": "HIGH", "reason": "", "justification": "x"}


@pytest.mark.parametrize(
    ("budget", "checked", "values", "message"),
    [
        (None, True, {"risk_severity": None}, LOWER),  # a check is MEDIUM
        ("1.00", True, {}, LOWER),
        ("1.00", True, {"risk_severity": None}, LOWER),
        (None, False, {}, LOWER),
        (None, False, {"risk_severity": None}, LOWER),
        (None, True, {"risk_severity": None, "revision": None}, "names the current revision"),
        ("1.00", True, {**HIGH, "revision": 2}, "names the current revision"),
        # What the application writes.
        (None, True, {}, None),
        ("1.00", True, HIGH, None),
        (None, False, HIGH, None),
    ],
)
def test_the_database_compares_an_approval_with_the_stored_risk(
    world: World,
    tenant: Tenant,
    monkeypatch: pytest.MonkeyPatch,
    budget: str | None,
    checked: bool,
    values: dict[str, Any],
    message: str | None,
) -> None:
    with tenant_context(tenant):
        cap(budget)
        if not checked:
            monkeypatch.setattr(services, "check_proposals", lambda *_args: None)
        order = a_proposal(world)
        row = approval_of(order, world.a.users["approver"], **values)
        if message:
            with pytest.raises(IntegrityError, match=message):
                insert("proposals_approval", **row)
        else:
            with transaction.atomic():
                insert("proposals_approval", **row)
                transaction.set_rollback(True)


@POSTGRES
def test_an_approval_waits_for_an_edit_that_is_under_way(transactional_audit_db: None) -> None:
    """In raw SQL too. Otherwise it would name the revision from before the edit."""
    company = Tenant.objects.create(name="Race", slug="race")
    buyer, approver = [
        member(User.objects.create_user(f"{role}@example.com", PASSWORD), company, role).user
        for role in ("buyer", "approver")
    ]
    with tenant_context(company):
        forecast_run(buyer)
        make_item("A")
        services.generate(buyer)
        order = Proposal.objects.get()
        row = approval_of(order, approver)
        changes = {order.lines.get().pk: LineEdit(quantity=Decimal(36))}
    errors: list[Exception] = []

    def run() -> None:
        try:
            insert("proposals_approval", **row)
        except Exception as exc:  # noqa: BLE001 (checked below)
            errors.append(exc)
        finally:
            connection.close()

    thread = threading.Thread(target=run)
    with tenant_context(company), transaction.atomic():
        edit_proposal(order.pk, actor=buyer, lines=changes)
        thread.start()
        thread.join(0.5)
        assert thread.is_alive()
    thread.join(20)
    (error,) = errors
    assert isinstance(error, IntegrityError) and "names the current revision" in str(error)


def test_a_decision_belongs_to_the_tenant_of_its_proposal(world: World, tenant: Tenant) -> None:
    user, other = world.a.users["approver"], {"tenant_id": world.b.tenant.pk}
    with tenant_context(tenant):
        order = a_proposal(world)
        for table, row in (
            ("proposals_approval", approval_of(order, user, **other)),
            ("proposals_rejection", record_of("rejected", order, user, **other)),
            ("proposals_cancellation", record_of("cancelled", order, user, **other)),
            ("proposals_placement", placement_of(order, user, **other)),
        ):
            with pytest.raises(IntegrityError, match="belongs to the tenant of its proposal"):
                insert(table, **row)
        approval = approve_now(order, user)
        document = {
            "proposal_id": order.pk,
            "approval_id": approval.pk,
            "state": "approved",
            "language": "en",
            "file_name": "x",
            "sha256": "x",
            "created_by_id": user.pk,
            "created_at": timezone.now(),
        }
        with pytest.raises(IntegrityError, match="belongs to the tenant of its proposal"):
            insert("proposals_orderdocument", **document, **other)


@POSTGRES
def test_a_rejection_and_its_record_come_together(world: World, tenant: Tenant) -> None:
    user = world.a.users["approver"]
    with tenant_context(tenant):
        order = a_proposal(world)
        with pytest.raises(IntegrityError, match="exactly while it has a rejection"):
            with transaction.atomic():
                raw_state(order, "rejected")
                commit()
        with pytest.raises(IntegrityError, match="exactly while it has a rejection"):
            with transaction.atomic():
                insert("proposals_rejection", **record_of("rejected", order, user))
                commit()
        insert("proposals_rejection", **record_of("rejected", order, user))
        raw_state(order, "rejected")
        commit()


@POSTGRES
@pytest.mark.parametrize("state", [State.PROPOSED, State.APPROVED, State.ORDERED])
def test_only_a_cancelled_order_has_a_cancellation(
    world: World, tenant: Tenant, state: State
) -> None:
    """Otherwise the real cancellation would fail, because there can be only one."""
    with tenant_context(tenant):
        order = a_proposal(world, state)
        row = record_of("cancelled", order, world.a.users["buyer"])
        with pytest.raises(IntegrityError, match="only a cancelled proposal has a cancellation"):
            with transaction.atomic():
                insert("proposals_cancellation", **row)
                commit()


@POSTGRES
@pytest.mark.parametrize("state", [State.PROPOSED, State.APPROVED])
def test_only_an_ordered_or_cancelled_order_has_a_placement(
    world: World, tenant: Tenant, state: State
) -> None:
    """Otherwise nobody could mark it as ordered, because there can be only one."""
    with tenant_context(tenant):
        order = a_proposal(world, state)
        with pytest.raises(IntegrityError, match="only an ordered or cancelled proposal"):
            with transaction.atomic():
                insert("proposals_placement", **placement_of(order, world.a.users["buyer"]))
                commit()


@POSTGRES
def test_every_trigger_function_has_a_fixed_search_path(db: None) -> None:
    """Migration 0013. A function that is created or replaced later has to set it too."""
    with connection.cursor() as cursor:
        cursor.execute(
            r"""
            SELECT DISTINCT p.proname, p.proconfig
              FROM pg_trigger t
              JOIN pg_class c ON c.oid = t.tgrelid
              JOIN pg_proc p ON p.oid = t.tgfoid
             WHERE NOT t.tgisinternal AND c.relname LIKE 'proposals\_%'
            """
        )
        settings = dict(cursor.fetchall())
    assert {"proposals_approval_severity", "proposals_decision_fits_state"} <= settings.keys()
    wrong = {n: c for n, c in settings.items() if c != ["search_path=public, pg_temp"]}
    assert wrong == {}


# ---- approvals from before the severity was recorded --------------------------------------------


@POSTGRES
def test_the_migrations_keep_the_approvals_that_exist(transactional_audit_db: None) -> None:
    """0010 and those after it, forward and back, on real rows."""

    def migrate(*targets: Any) -> None:
        MigrationExecutor(connection).migrate(list(targets))

    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    before = ("proposals", "0009_cancellation")
    company = Tenant.objects.create(name="Old", slug="old")
    buyer, approver = [
        member(User.objects.create_user(f"{role}@example.com", PASSWORD), company, role).user
        for role in ("buyer", "approver")
    ]
    with tenant_context(company):
        forecast_run(buyer)
        make_item("A")
        services.generate(buyer)
        order = Proposal.objects.get()
        row = approval_of(order, approver, content_hash=content_hash(order.pk))
        for name in ("justification", "revision", "risk_severity"):
            del row[name]
        try:
            migrate(before)
            with transaction.atomic():
                insert("proposals_approval", **row)
                raw_state(order, "approved")
            for _ in range(2):  # and again after going back
                migrate(*latest)
                old = Approval.objects.get()
                assert (old.reason, old.justification) == ("x", "")
                assert (old.revision, old.risk_severity, old.voided_at) == (None, None, None)
                with pytest.raises(IntegrityError, match="an approval never changes"):
                    with transaction.atomic(), connection.cursor() as cursor:
                        cursor.execute("UPDATE proposals_approval SET risk_severity = 'HIGH'")
                migrate(before)
            migrate(*latest)
            with pytest.raises(IntegrityError, match="cannot decide"):
                insert("proposals_approval", **approval_of(order, buyer))
            # It still counts, and can be void. The next one says what its risk was.
            change_state(order.pk, State.PROPOSED, actor=buyer)
            approve_now(order, approver)
            with pytest.raises(RuntimeError, match="Refusing to reverse"):
                migrate(before)
        finally:
            migrate(*latest)
        assert Approval.objects.get(voided_at__isnull=True).revision == 1
        order_now(order, buyer)
