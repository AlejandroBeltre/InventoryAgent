"""S2-17: the platform audit log (events with no tenant).

Mirrors tests/test_audit.py for the three append-only layers, and adds what is specific to a
table that has no tenant scope: its reads are refused unless they use the one named path, and
nothing outside audit/ may name the model.
"""

from __future__ import annotations

import ast
import importlib
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from accounts.models import User
from audit.checks import PROTECTED_TABLES, audit_checks, find_append_only_problems
from audit.context import _allow_platform_write, _allow_write, correlation_scope
from audit.exceptions import (
    AppendOnlyViolation,
    AuditNotInTransaction,
    AuditWriteForbidden,
    InvalidAuditEvent,
    PlatformAuditReadForbidden,
)
from audit.models import (
    AuditEvent,
    PlatformAuditEvent,
    PlatformAuditManager,
    PlatformInternalManager,
)
from audit.services import record_event, record_platform_event
from django.apps import apps
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import FieldError
from django.db import DatabaseError, connection, transaction
from django.db.models import Count, Exists, OuterRef, ProtectedError, Subquery
from tenants.context import tenant_context
from tenants.models import Tenant, TenantManager, TenantOwnedModel

from tests.harness.sources import production_sources
from tests.test_audit import (
    IS_POSTGRES,
    SETTINGS_LABEL_LITERAL,
    _event_construction_offenders,
    _pg_error_code,
)

pytestmark = pytest.mark.django_db

TABLE = "audit_platformauditevent"

# These tests exercise the MECHANICS of the log (append-only layers, read guards, the secret
# tripwire, size caps) with throwaway event types and payloads. Since S2-01 every real event
# type needs an entry in audit.payloads; here they are exempted for the test only. The
# allowlist itself is tested in tests/test_payload_allowlist.py.
THROWAWAY_EVENT_TYPES = frozenset(
    {
        "a.b",
        "c.d",
        "x.y",
        "tenant.created",
        "bootstrap.ran",
        "user.created",
        "user.password_changed",
    }
)


@pytest.fixture(autouse=True)
def _throwaway_event_types(monkeypatch: pytest.MonkeyPatch) -> None:
    from audit import payloads

    monkeypatch.setattr(payloads, "UNRESTRICTED_EVENT_TYPES", THROWAWAY_EVENT_TYPES)


@pytest.fixture
def tenant() -> Tenant:
    return Tenant.objects.create(name="A", slug="a")


@pytest.fixture
def user() -> User:
    return User.objects.create_user("u@example.com", "pw")


@pytest.fixture
def operator() -> User:
    return User.objects.create_superuser("op@example.com", "pw")


@pytest.fixture
def event(user: User) -> PlatformAuditEvent:
    return record_platform_event(event_type="user.password_changed", actor=user, payload={"k": 1})


def all_events(operator: User) -> list[PlatformAuditEvent]:
    return list(PlatformAuditEvent.objects.read_as_platform_operator(operator=operator))


# ---- record_platform_event ---------------------------------------------------------------


def test_record_platform_event_stores_everything(tenant: Tenant, operator: User) -> None:
    ev = record_platform_event(
        event_type="tenant.created",
        actor=operator,
        target=tenant,
        payload={"slug": "a", "n": 1},
        correlation_id="req-1",
    )
    (row,) = all_events(operator)
    assert row.pk == ev.pk
    assert row.actor_id == operator.pk
    assert row.event_type == "tenant.created"
    assert row.target_model == "tenants.Tenant"
    assert row.target_id == str(tenant.pk)
    assert row.payload == {"slug": "a", "n": 1}
    assert row.correlation_id == "req-1"
    assert row.created_at is not None


def test_system_actor_and_no_target() -> None:
    ev = record_platform_event(event_type="bootstrap.ran", actor=None)
    assert ev.actor_id is None
    assert ev.target_model == "" and ev.target_id == ""
    assert ev.correlation_id == ""


def test_correlation_scope_is_picked_up(operator: User) -> None:
    with correlation_scope("scope-9"):
        record_platform_event(event_type="a.b", actor=None)
    assert all_events(operator)[0].correlation_id == "scope-9"


def test_works_inside_a_tenant_context_too(tenant: Tenant, user: User) -> None:
    """A password change happens in a tenant request but is not tenant data."""
    with tenant_context(tenant):
        ev = record_platform_event(event_type="user.password_changed", actor=user)
    assert ev.pk is not None


@pytest.mark.parametrize(
    "bad",
    ["", "created", "Item.Created", "a..b", "a.b c", "x" * 101, "a.b\n", "a.b\r\n", "\na.b"],
)
def test_rejects_bad_event_type(bad: str) -> None:
    with pytest.raises(InvalidAuditEvent):
        record_platform_event(event_type=bad, actor=None)


def test_rejects_non_json_payload() -> None:
    with pytest.raises(InvalidAuditEvent):
        record_platform_event(event_type="a.b", actor=None, payload={"x": object()})


def test_refuses_outside_a_transaction() -> None:
    with patch("audit.services.connection") as fake:
        fake.in_atomic_block = False
        with pytest.raises(AuditNotInTransaction, match="record_platform_event"):
            record_platform_event(event_type="a.b", actor=None)


def test_event_rolls_back_with_the_mutation(operator: User) -> None:
    with pytest.raises(RuntimeError), transaction.atomic():
        record_platform_event(event_type="a.b", actor=None)
        raise RuntimeError("mutation failed")
    assert all_events(operator) == []


def test_failing_event_aborts_the_mutation() -> None:
    with pytest.raises(InvalidAuditEvent), transaction.atomic():
        Tenant.objects.create(name="Z", slug="z")
        record_platform_event(event_type="BAD", actor=None)
    assert not Tenant.objects.filter(slug="z").exists()


def test_actor_must_be_a_saved_user_instance(user: User) -> None:
    for bad in (User(email="x@example.com"), user.pk, str(user.pk), object(), AnonymousUser()):
        with pytest.raises(InvalidAuditEvent):
            record_platform_event(event_type="a.b", actor=bad)  # type: ignore[arg-type]


def test_target_must_be_saved() -> None:
    with pytest.raises(InvalidAuditEvent):
        record_platform_event(event_type="a.b", actor=None, target=Tenant(name="n", slug="n"))


@pytest.mark.parametrize("bad", ["", "x" * 65, "a b", "a/b", "é", "a\nb", "ok\n"])
def test_correlation_id_is_bounded(bad: str) -> None:
    with pytest.raises(InvalidAuditEvent):
        record_platform_event(event_type="a.b", actor=None, correlation_id=bad)


@pytest.mark.parametrize(
    "payload",
    [
        {"password": "x"},
        {"new_password": "x"},
        {"API_KEY": "x"},
        {"nested": {"auth_token": "x"}},
        {"list": [{"client_secret": "x"}]},
        {"otp": "123456"},
        {"Authorization": "Bearer x"},
        # S2-17 review F2: keys that used to be accepted
        {"passphrase": "x"},
        {"jwt": "x"},
        {"bearer": "x"},
        {"cookie": "x"},
        {"dsn": "x"},
        {"database_url": "x"},
        {"access_key": "x"},
        {"signing_key": "x"},
        {"key": "x"},
        {"hash": "x"},
        {"pwd": "x"},
        {"pin": "x"},
        {"mfa_seed": "x"},
        {"sessionid": "x"},
        {"pass-word": "x"},
        {"Pass Word": "x"},
        {"PASS_WORD": "x"},
        {"new_otp": "x"},
        {"p\u0430ssword": "x"},  # Cyrillic a: non-ASCII keys are refused outright
        {"\uff50assword": "x"},  # fullwidth p
        {"a": {"b": [{"c": {"session_key": "x"}}]}},
    ],
)
def test_secret_looking_payload_keys_are_refused(payload: dict[str, Any]) -> None:
    with pytest.raises(InvalidAuditEvent):
        record_platform_event(event_type="a.b", actor=None, payload=payload)


@pytest.mark.parametrize(
    "value",
    [
        "Bearer abcdefgh12345678",
        "basic dXNlcjpwYXNzd29yZA==",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdef",
        "-----BEGIN RSA PRIVATE KEY-----",
        "postgres://user:hunter2@db.example.com/app",
        "0123456789abcdef0123456789abcdef",
        "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVowMTIzNDU2Nzg5",
        '{"password": "x"}',
        '{"a": [{"api_key": "x"}]}',
    ],
)
def test_secret_shaped_values_are_refused_under_any_key(value: str) -> None:
    with pytest.raises(InvalidAuditEvent, match="secrets"):
        record_platform_event(event_type="a.b", actor=None, payload={"note": value})
    with pytest.raises(InvalidAuditEvent, match="secrets"):
        record_platform_event(event_type="a.b", actor=None, payload={"l": [{"x": value}]})


def test_refusal_message_does_not_echo_the_secret_value() -> None:
    with pytest.raises(InvalidAuditEvent) as info:
        record_platform_event(
            event_type="a.b", actor=None, payload={"note": "Bearer supersecretvalue123"}
        )
    assert "supersecretvalue123" not in str(info.value)


def _nested(levels: int) -> dict[str, Any]:
    root: dict[str, Any] = {}
    node = root
    for _ in range(levels - 1):
        node["a"] = {}
        node = node["a"]
    return root


def test_payload_size_and_depth_are_capped() -> None:
    with pytest.raises(InvalidAuditEvent, match="nested"):  # not a raw RecursionError
        record_platform_event(event_type="a.b", actor=None, payload=_nested(3000))
    with pytest.raises(InvalidAuditEvent, match="nested"):
        record_platform_event(event_type="a.b", actor=None, payload=_nested(9))
    record_platform_event(event_type="a.b", actor=None, payload=_nested(8))
    with pytest.raises(InvalidAuditEvent, match="larger"):
        record_platform_event(event_type="a.b", actor=None, payload={"x": "y" * 20_000})
    with pytest.raises(InvalidAuditEvent, match="larger"):
        record_platform_event(event_type="a.b", actor=None, payload={"x": ["\u00e9" * 1000] * 10})


@pytest.mark.parametrize(
    "payload",
    [
        {"hotpath": 1},
        {"key_id": "k1"},
        {"monkey": "x"},
        {"id": "3f2b8c1e-5d4a-4e6b-9c7d-1a2b3c4d5e6f"},
        {"at": "2026-12-20T10:00:00+00:00", "email_domain": "example.com"},
    ],
)
def test_tripwire_does_not_refuse_ordinary_payloads(payload: dict[str, Any]) -> None:
    record_platform_event(event_type="a.b", actor=None, payload=payload)


def test_non_secret_payload_passes() -> None:
    record_platform_event(
        event_type="a.b", actor=None, payload={"changed": ["email"], "ip": "10.0.0.1"}
    )


# ---- layer 1: Python ----------------------------------------------------------------------


def test_python_save_on_existing_row_refused(event: PlatformAuditEvent) -> None:
    event.event_type = "x.y"
    with pytest.raises(AppendOnlyViolation):
        event.save()
    with pytest.raises(AppendOnlyViolation):
        event.save(update_fields=["event_type"])
    with pytest.raises(AppendOnlyViolation):
        event.save_base(force_insert=True)
    with pytest.raises(AppendOnlyViolation):
        event.save_base(force_update=True)


def test_python_preset_pk_cannot_overwrite(event: PlatformAuditEvent) -> None:
    clone = PlatformAuditEvent(pk=event.pk, event_type="x.y")
    with _allow_platform_write(), pytest.raises(DatabaseError), transaction.atomic():
        clone.save()


def test_python_delete_refused(event: PlatformAuditEvent) -> None:
    with pytest.raises(AppendOnlyViolation):
        event.delete()


def test_python_queryset_mutations_refused(event: PlatformAuditEvent, operator: User) -> None:
    unlocked = PlatformAuditEvent.objects.read_as_platform_operator(operator=operator)
    for qs in (
        PlatformAuditEvent.objects.all(),
        PlatformAuditEvent._base_manager.all(),
        unlocked,
        unlocked.filter(pk=event.pk),
    ):
        with pytest.raises(AppendOnlyViolation):
            qs.update(event_type="x.y")
        with pytest.raises(AppendOnlyViolation):
            qs.delete()
        with pytest.raises(AppendOnlyViolation):
            qs.bulk_update([event], ["event_type"])
        with pytest.raises(AppendOnlyViolation):
            qs.bulk_create([PlatformAuditEvent(event_type="x.y")])
        with pytest.raises(AppendOnlyViolation):
            qs.update_or_create(event_type="x.y")
        with pytest.raises(AppendOnlyViolation):
            qs._raw_delete(using="default")
    assert len(all_events(operator)) == 1


def test_direct_construction_paths_are_refused(operator: User) -> None:
    with pytest.raises(AuditWriteForbidden):
        PlatformAuditEvent(event_type="po.approved").save()
    with pytest.raises(AuditWriteForbidden):
        PlatformAuditEvent.objects.create(event_type="a.b")
    with pytest.raises(AuditWriteForbidden):
        PlatformAuditEvent._default_manager.create(event_type="a.b")
    with pytest.raises(AuditWriteForbidden):
        PlatformAuditEvent._base_manager.create(event_type="a.b")
    with pytest.raises(AuditWriteForbidden):
        PlatformAuditEvent(event_type="x.y").save_base(force_insert=True)
    with pytest.raises(AuditWriteForbidden):
        apps.get_model("audit", "PlatformAuditEvent")(event_type="x.y").save()
    with pytest.raises(AuditWriteForbidden):
        PlatformAuditEvent.objects.read_as_platform_operator(operator=operator).create(
            event_type="a.b"
        )
    assert all_events(operator) == []


def test_tenant_audit_gate_does_not_open_the_platform_gate(tenant: Tenant) -> None:
    with tenant_context(tenant), _allow_write(), pytest.raises(AuditWriteForbidden):
        PlatformAuditEvent(event_type="x.y").save()


def test_platform_gate_does_not_open_the_tenant_gate(tenant: Tenant) -> None:
    with tenant_context(tenant), _allow_platform_write(), pytest.raises(AuditWriteForbidden):
        AuditEvent(event_type="x.y").save()


def test_write_gate_is_closed_after_record_platform_event() -> None:
    record_platform_event(event_type="a.b", actor=None)
    with pytest.raises(AuditWriteForbidden):
        PlatformAuditEvent(event_type="x.y").save()
    with pytest.raises(InvalidAuditEvent), transaction.atomic():
        record_platform_event(event_type="BAD", actor=None)
    with pytest.raises(AuditWriteForbidden):
        PlatformAuditEvent(event_type="x.y").save()


def test_actor_with_platform_events_cannot_be_deleted(
    tenant: Tenant, event: PlatformAuditEvent, user: User, operator: User
) -> None:
    """on_delete=PROTECT: deleting a user neither cascades into nor nulls the log.

    The deletion collector also reads the tenant-scoped AuditEvent table, so (as in
    test_audit.py) it needs a tenant context; the platform table is protected within it.
    """
    with tenant_context(tenant), pytest.raises(ProtectedError), transaction.atomic():
        user.delete()
    assert len(all_events(operator)) == 1


def test_deleting_a_user_without_platform_events_is_not_blocked_by_the_read_gate(
    tenant: Tenant,
) -> None:
    """The collector reads through the base manager; it must not hit the read refusal."""
    lonely = User.objects.create_user("lonely@example.com", "pw")
    with tenant_context(tenant):
        lonely.delete()
    assert not User.objects.filter(email="lonely@example.com").exists()


# ---- reads: no tenant scope, so the default manager refuses ----------------------------------

READS: list[Callable[[Any], Any]] = [
    lambda m: list(m.all()),
    lambda m: m.count(),
    lambda m: m.all().count(),
    lambda m: m.exists(),
    lambda m: m.filter(event_type="a.b").exists(),
    lambda m: m.first(),
    lambda m: m.last(),
    lambda m: m.get(pk=1),
    lambda m: m.all()[0],
    lambda m: list(m.all()[:5]),
    lambda m: len(m.all()),
    lambda m: bool(m.all()),
    lambda m: list(m.values("payload")),
    lambda m: list(m.values_list("payload", flat=True)),
    lambda m: list(m.all().iterator()),
    lambda m: m.aggregate(n=Count("id")),
    lambda m: m.in_bulk([1]),
    lambda m: m.latest("created_at"),
    lambda m: m.get_or_create(event_type="a.b"),
    lambda m: m.order_by("-id").first(),
    lambda m: list(m.none()),
    lambda m: list(m.raw("SELECT * FROM audit_platformauditevent")),
    lambda m: list(m.select_related("actor")),
    lambda m: list(m.defer("payload")),
    lambda m: m.all().explain(),
    lambda m: m.contains(PlatformAuditEvent(pk=1)),
]


@pytest.mark.parametrize("read", READS, ids=range(len(READS)))
def test_default_manager_refuses_every_read(
    read: Callable[[Any], Any], event: PlatformAuditEvent
) -> None:
    for manager in (PlatformAuditEvent.objects, PlatformAuditEvent._default_manager):
        with pytest.raises(PlatformAuditReadForbidden):
            read(manager)


def _subquery_forms() -> list[Callable[[Any], Any]]:
    """Forms that embed the platform queryset in ANOTHER model's query (S2-17 review F1)."""
    return [
        lambda m: list(User.objects.annotate(has=Exists(m.filter(actor=OuterRef("pk"))))),
        lambda m: list(User.objects.filter(pk__in=m.values("actor"))),
        lambda m: list(User.objects.filter(pk__in=m.filter(event_type="a.b").values("actor_id"))),
        lambda m: list(
            User.objects.annotate(x=Subquery(m.filter(actor=OuterRef("pk")).values("payload")[:1]))
        ),
        lambda m: list(User.objects.filter(Exists(m.filter(actor=OuterRef("pk"))))),
        lambda m: list(User.objects.exclude(pk__in=m.values("actor"))),
        lambda m: User.objects.filter(pk__in=m.values("actor")).exists(),
        lambda m: User.objects.filter(pk__in=m.values("actor")).count(),
    ]


@pytest.mark.parametrize("form", range(8))
def test_default_manager_refuses_subquery_forms_inside_a_tenant_context(
    form: int, tenant: Tenant, event: PlatformAuditEvent
) -> None:
    """Closed at runtime: the locked query refuses to be compiled into another query."""
    run = _subquery_forms()[form]
    with tenant_context(tenant):
        with pytest.raises(PlatformAuditReadForbidden):
            run(PlatformAuditEvent.objects)
        with pytest.raises(PlatformAuditReadForbidden):
            run(PlatformAuditEvent._default_manager)


def test_subquery_forms_work_for_the_operator_path(
    event: PlatformAuditEvent, operator: User, user: User
) -> None:
    unlocked = PlatformAuditEvent.objects.read_as_platform_operator(operator=operator)
    rows = list(User.objects.annotate(has=Exists(unlocked.filter(actor=OuterRef("pk")))))
    assert {u.pk: getattr(u, "has") for u in rows}[user.pk] is True  # noqa: B009
    assert list(User.objects.filter(pk__in=unlocked.values("actor"))) == [user]


def _combinator_forms() -> list[Callable[[Any], Any]]:
    """Set operations between another model's query and the platform queryset (review R1)."""

    def users() -> Any:
        return User.objects.order_by().values_list("email", flat=True)

    def mine(m: Any) -> Any:
        return m.order_by().values_list("event_type", flat=True)

    return [
        lambda m: list(users().union(mine(m))),
        lambda m: list(users().union(mine(m), all=True)),
        lambda m: list(users().intersection(mine(m))),
        lambda m: list(users().difference(mine(m))),
        lambda m: list(mine(m).union(users())),
        lambda m: list(mine(m).intersection(users())),
        lambda m: list(mine(m).difference(users())),
        lambda m: users().union(mine(m)).count(),
        lambda m: users().union(mine(m)).exists(),
    ]


@pytest.mark.parametrize("form", range(9))
def test_default_manager_refuses_set_combinators_inside_a_tenant_context(
    form: int, tenant: Tenant, event: PlatformAuditEvent
) -> None:
    run = _combinator_forms()[form]
    with tenant_context(tenant):
        with pytest.raises(PlatformAuditReadForbidden):
            run(PlatformAuditEvent.objects)
        with pytest.raises(PlatformAuditReadForbidden):
            run(PlatformAuditEvent._default_manager)


def test_combinators_work_for_the_operator_path(
    event: PlatformAuditEvent, operator: User, user: User
) -> None:
    unlocked = PlatformAuditEvent.objects.read_as_platform_operator(operator=operator)
    emails = User.objects.order_by().values_list("email", flat=True)
    events = unlocked.order_by().values_list("event_type", flat=True)
    assert "user.password_changed" in list(emails.union(events))
    assert "user.password_changed" in list(emails.union(events, all=True))
    assert list(events.intersection(emails)) == []
    assert list(events.difference(emails)) == ["user.password_changed"]


def test_deeply_bracketed_string_payload_is_a_clean_refusal() -> None:
    with pytest.raises(InvalidAuditEvent, match="nested too deeply"):
        record_platform_event(event_type="a.b", actor=None, payload={"note": "[" * 10_000})
    with pytest.raises(InvalidAuditEvent):
        record_platform_event(
            event_type="a.b", actor=None, payload={"note": "[" * 5_000 + "]" * 5_000}
        )


def test_limit_the_internal_base_manager_can_still_be_used_in_subqueries(
    tenant: Tenant, event: PlatformAuditEvent, user: User
) -> None:
    """Known limit: `_base_manager` (Django's own, needed by the PROTECT check) is unlocked.
    Only the AST ban on naming the model or `_base_manager` stops its use outside audit/."""
    with tenant_context(tenant):
        qs = User.objects.filter(pk__in=PlatformAuditEvent._base_manager.values("actor"))
        assert list(qs) == [user]


def test_a_chained_queryset_is_still_refused(event: PlatformAuditEvent) -> None:
    qs = PlatformAuditEvent.objects.filter(event_type="a.b").order_by("id")[:3]
    with pytest.raises(PlatformAuditReadForbidden):
        list(qs)


def test_unlocking_one_queryset_does_not_unlock_the_manager(
    event: PlatformAuditEvent, operator: User
) -> None:
    unlocked = PlatformAuditEvent.objects.read_as_platform_operator(operator=operator)
    assert len(unlocked) == 1
    with pytest.raises(PlatformAuditReadForbidden):
        len(PlatformAuditEvent.objects.all())


def test_operator_read_path_works_and_stays_unlocked_through_chaining(
    event: PlatformAuditEvent, operator: User
) -> None:
    qs = PlatformAuditEvent.objects.read_as_platform_operator(operator=operator)
    assert qs.count() == 1
    assert qs.filter(event_type="user.password_changed").exists()
    assert qs.order_by("-id")[:1][0].pk == event.pk
    assert list(qs.values_list("event_type", flat=True)) == ["user.password_changed"]
    with pytest.raises(PlatformAuditReadForbidden):
        PlatformAuditEvent.objects.count()


def test_operator_read_is_refused_inside_a_tenant_context(
    tenant: Tenant, event: PlatformAuditEvent, operator: User
) -> None:
    """A tenant request must not reach the platform log, whoever the user is."""
    with tenant_context(tenant):
        with pytest.raises(PlatformAuditReadForbidden, match="tenant context"):
            PlatformAuditEvent.objects.read_as_platform_operator(operator=operator)
        with pytest.raises(PlatformAuditReadForbidden):
            PlatformAuditEvent.objects.count()
        with pytest.raises(PlatformAuditReadForbidden):
            list(PlatformAuditEvent.objects.all())


def test_limit_a_queryset_made_outside_a_tenant_keeps_working_inside_one(
    tenant: Tenant, event: PlatformAuditEvent, operator: User
) -> None:
    """Documents a known limit. A queryset obtained outside a tenant context still works if
    carried into one. The AST ban (nothing outside audit/ may name the model or the reader)
    is what stops a request handler from holding such a queryset."""
    qs = PlatformAuditEvent.objects.read_as_platform_operator(operator=operator)
    with tenant_context(tenant):
        assert qs.count() == 1


@pytest.mark.parametrize("who", ["unsaved", "inactive", "none", "string", "pk"])
def test_operator_must_be_a_saved_active_user(who: str, user: User) -> None:
    inactive = User.objects.create_user("gone@example.com", "pw")
    inactive.is_active = False
    inactive.save()
    bad: Any = {
        "unsaved": User(email="x@example.com"),
        "inactive": inactive,
        "none": None,
        "string": "root",
        "pk": user.pk,
    }[who]
    with pytest.raises(PlatformAuditReadForbidden):
        PlatformAuditEvent.objects.read_as_platform_operator(operator=bad)


def test_the_model_is_not_tenant_scoped_and_is_listed_as_exempt(settings: Any) -> None:
    assert not issubclass(PlatformAuditEvent, TenantOwnedModel)
    assert not isinstance(PlatformAuditEvent._default_manager, TenantManager)
    assert "audit.PlatformAuditEvent" in settings.TENANT_EXEMPT_MODELS
    assert not hasattr(PlatformAuditEvent, "tenant")


def test_default_manager_is_the_locking_manager_and_base_manager_is_internal() -> None:
    assert isinstance(PlatformAuditEvent._default_manager, PlatformAuditManager)
    assert PlatformAuditEvent._default_manager is PlatformAuditEvent.objects
    assert isinstance(PlatformAuditEvent._base_manager, PlatformInternalManager)


def test_no_reverse_lookup_from_the_user(user: User, event: PlatformAuditEvent) -> None:
    """related_name='+': a user query cannot traverse into the log."""
    with pytest.raises(FieldError):
        list(User.objects.filter(**{"platformauditevent__isnull": False}))


# ---- layer 2: database triggers ------------------------------------------------------------


def test_database_trigger_refuses_update_and_delete(event: PlatformAuditEvent) -> None:
    with connection.cursor() as cur:
        with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
            cur.execute(f"UPDATE {TABLE} SET payload = '{{}}'")  # noqa: S608
        with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
            cur.execute(f"DELETE FROM {TABLE}")  # noqa: S608
        cur.execute(f"SELECT count(*) FROM {TABLE}")  # noqa: S608
        row = cur.fetchone()
        assert row is not None and row[0] == 1


@pytest.mark.skipif(not IS_POSTGRES, reason="TRUNCATE trigger exists only on Postgres")
def test_database_trigger_refuses_truncate(event: PlatformAuditEvent) -> None:
    with connection.cursor() as cur:
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
        with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
            cur.execute(f"TRUNCATE {TABLE}")  # noqa: S608


@pytest.mark.skipif(IS_POSTGRES, reason="SQLite-only trigger")
def test_sqlite_insert_or_replace_is_refused(event: PlatformAuditEvent) -> None:
    with connection.cursor() as cur, pytest.raises(DatabaseError, match="append-only"):
        with transaction.atomic():
            cur.execute(
                f"INSERT OR REPLACE INTO {TABLE} (id, actor_id, event_type, target_model, "  # noqa: S608
                "target_id, payload, correlation_id, created_at) "
                "SELECT id, actor_id, 'x.y', '', '', '{}', '', created_at FROM " + TABLE
            )


@pytest.mark.skipif(not IS_POSTGRES, reason="Postgres-only trigger check")
def test_postgres_triggers_are_installed() -> None:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT tgname FROM pg_trigger WHERE tgrelid = %s::regclass AND NOT tgisinternal",
            [TABLE],
        )
        names = {r[0] for r in cur.fetchall()}
    assert names == {
        "audit_platformauditevent_no_update_delete",
        "audit_platformauditevent_no_truncate",
    }


@pytest.mark.skipif(IS_POSTGRES, reason="SQLite trigger listing")
def test_sqlite_triggers_are_installed() -> None:
    with connection.cursor() as cur:
        cur.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name=%s", [TABLE])
        names = {r[0] for r in cur.fetchall()}
    assert names == {
        "audit_platformauditevent_no_update",
        "audit_platformauditevent_no_delete",
        "audit_platformauditevent_no_replace",
    }


def test_trigger_migration_refuses_unknown_vendor() -> None:
    module = importlib.import_module("audit.migrations.0004_platform_append_only_triggers")
    editor = MagicMock()
    editor.connection.vendor = "mysql"
    with pytest.raises(NotImplementedError, match="unprotected"):
        module.create_triggers(None, editor)
    editor.execute.assert_not_called()


# ---- layer 3: privileges (Postgres only; runs in CI) -----------------------------------------


def _make_role(cur: Any, role: str, *tables: str) -> None:
    cur.execute("SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = current_user")
    row = cur.fetchone()
    assert row is not None and row[0], "test DB user must be allowed to CREATE ROLE"
    cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
    cur.execute(f"CREATE ROLE {role} NOLOGIN")
    cur.execute(f"GRANT USAGE ON SCHEMA public TO {role}")
    for table in tables:
        cur.execute(f"GRANT SELECT, INSERT ON {table} TO {role}")
        cur.execute("SELECT pg_get_serial_sequence(%s, 'id')", [table])
        sequence = cur.fetchone()
        if sequence and sequence[0]:
            cur.execute(f"GRANT USAGE ON SEQUENCE {sequence[0]} TO {role}")


def _current_user(cur: Any) -> str:
    cur.execute("SELECT current_user")
    row = cur.fetchone()
    assert row is not None
    return str(row[0])


@pytest.mark.skipif(not IS_POSTGRES, reason="Role privileges exist only on Postgres; runs in CI.")
def test_restricted_role_cannot_update_or_delete(event: PlatformAuditEvent) -> None:
    role = "platform_audit_restricted_test_role"
    with connection.cursor() as cur:
        _make_role(cur, role, TABLE)
        # Triggers would also refuse; disable them in this (rolled-back) transaction so the
        # failure observed can only come from the privilege check.
        cur.execute(f"ALTER TABLE {TABLE} DISABLE TRIGGER USER")
        cur.execute(f"SET ROLE {role}")
        try:
            cur.execute(f"SELECT count(*) FROM {TABLE}")  # noqa: S608
            for statement in (
                f"UPDATE {TABLE} SET payload = '{{}}'",  # noqa: S608
                f"DELETE FROM {TABLE}",  # noqa: S608
                f"TRUNCATE {TABLE}",
            ):
                with pytest.raises(DatabaseError) as info, transaction.atomic():
                    cur.execute(statement)
                assert _pg_error_code(info.value) == "42501", statement
                assert "permission denied" in str(info.value)
            cur.execute(
                f"INSERT INTO {TABLE} (event_type, target_model, target_id, payload, "  # noqa: S608
                "correlation_id, created_at) VALUES ('x.y', '', '', '{}', '', now())"
            )
        finally:
            cur.execute("RESET ROLE")
        cur.execute(f"SELECT count(*) FROM {TABLE}")  # noqa: S608
        count = cur.fetchone()
        assert count is not None and count[0] == 2


@pytest.mark.skipif(not IS_POSTGRES, reason="Role privileges exist only on Postgres; runs in CI.")
def test_guard_covers_the_platform_table(event: PlatformAuditEvent) -> None:
    role = "platform_guard_test_role"
    audit_table = AuditEvent._meta.db_table
    with connection.cursor() as cur:
        _make_role(cur, role, audit_table, TABLE)

        # as the connecting superuser the platform table is reported too
        as_super = find_append_only_problems(connection)
        for privilege in ("UPDATE", "DELETE", "TRUNCATE"):
            assert f"role {_current_user(cur)!r} has {privilege} on {TABLE}" in as_super

        # as the restricted role (SELECT, INSERT on both tables): clean
        cur.execute(f"SET ROLE {role}")
        try:
            assert find_append_only_problems(connection) == []
            assert audit_checks(require_restricted=True, connection=connection) == []
        finally:
            cur.execute("RESET ROLE")

        # table-level UPDATE on ONLY the platform table is caught
        cur.execute(f"GRANT UPDATE ON {TABLE} TO {role}")
        cur.execute(f"SET ROLE {role}")
        try:
            problems = find_append_only_problems(connection)
            assert any(f"has UPDATE on {TABLE}" in p for p in problems)
            assert not any(f"has UPDATE on {audit_table}" in p for p in problems)
        finally:
            cur.execute("RESET ROLE")
        cur.execute(f"REVOKE UPDATE ON {TABLE} FROM {role}")

        # column-level UPDATE on the platform table is caught
        cur.execute(f"GRANT UPDATE (payload) ON {TABLE} TO {role}")
        cur.execute(f"SET ROLE {role}")
        try:
            problems = find_append_only_problems(connection)
            assert any(f"column-level UPDATE on {TABLE}" in p for p in problems)
            ids = [m.id for m in audit_checks(require_restricted=True, connection=connection)]
            assert ids == ["audit.E001"]
        finally:
            cur.execute("RESET ROLE")
        cur.execute(f"REVOKE UPDATE (payload) ON {TABLE} FROM {role}")

        # a disabled platform trigger is reported even for the restricted role
        cur.execute(f"ALTER TABLE {TABLE} DISABLE TRIGGER audit_platformauditevent_no_truncate")
        cur.execute(f"SET ROLE {role}")
        try:
            assert any(
                "audit_platformauditevent_no_truncate is not enabled" in p
                for p in find_append_only_problems(connection)
            )
        finally:
            cur.execute("RESET ROLE")
        cur.execute(f"ALTER TABLE {TABLE} ENABLE TRIGGER audit_platformauditevent_no_truncate")

        # a missing trigger is reported (dropped inside this rolled-back transaction)
        cur.execute(f"DROP TRIGGER audit_platformauditevent_no_update_delete ON {TABLE}")
        assert any(
            "trigger audit_platformauditevent_no_update_delete is missing" in p
            for p in find_append_only_problems(connection)
        )


def _audit_tables_from_the_registry() -> set[str]:
    """Every table of the audit app, plus any other model whose table name says 'audit'."""
    tables = {m._meta.db_table for m in apps.get_app_config("audit").get_models()}
    tables |= {m._meta.db_table for m in apps.get_models() if "audit" in m._meta.db_table.lower()}
    return tables


def test_protected_tables_match_the_models_registry() -> None:
    """A new audit model must be added to PROTECTED_TABLES, or this fails (S2-12 F2)."""
    assert _audit_tables_from_the_registry() == {t.table for t in PROTECTED_TABLES}


def test_every_append_only_model_has_a_protected_table(tenant: Tenant) -> None:
    """Also catches an append-only model outside the audit app: any model whose default or
    base manager returns a queryset built on the append-only mixin."""
    from audit.models import _AppendOnlyMixin

    found: set[str] = set()
    with tenant_context(tenant):
        for model in apps.get_models():
            for manager in (model._default_manager, model._base_manager):
                if isinstance(manager.all(), _AppendOnlyMixin):
                    found.add(model._meta.db_table)
    assert found == {t.table for t in PROTECTED_TABLES}


def test_every_protected_table_has_its_triggers_installed() -> None:
    with connection.cursor() as cur:
        for spec in PROTECTED_TABLES:
            if IS_POSTGRES:
                cur.execute(
                    "SELECT tgname FROM pg_trigger WHERE tgrelid = %s::regclass "
                    "AND NOT tgisinternal",
                    [spec.table],
                )
                expected = spec.postgres_triggers
            else:
                cur.execute(
                    "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name=%s",
                    [spec.table],
                )
                expected = spec.sqlite_triggers
            assert {r[0] for r in cur.fetchall()} == set(expected), spec.table


GRANTS_SQL = Path(__file__).resolve().parent.parent.parent / ".github" / "scripts" / "db-grants.sql"


def grants_append_only_tables(sql: str) -> set[str]:
    """The table names in the `\\set append_only_tables 'a,b'` line of db-grants.sql."""
    found = re.findall(r"^\\set\s+append_only_tables\s+'([^']*)'", sql, flags=re.MULTILINE)
    assert len(found) == 1, "expected exactly one append_only_tables line"
    return {name.strip() for name in found[0].split(",") if name.strip()}


def test_grants_list_parser() -> None:
    sql = "x\n\\set append_only_tables 'audit_auditevent,audit_platformauditevent'\ny"
    assert grants_append_only_tables(sql) == {"audit_auditevent", "audit_platformauditevent"}
    with pytest.raises(AssertionError):
        grants_append_only_tables("nothing here")


def test_grants_script_lists_exactly_the_protected_tables() -> None:
    """Hard failure, not a skip, if the script moves (S2-12 is on main)."""
    assert GRANTS_SQL.exists(), f"{GRANTS_SQL} is missing: update GRANTS_SQL if it moved"
    sql = GRANTS_SQL.read_text(encoding="utf-8")
    assert grants_append_only_tables(sql) == {t.table for t in PROTECTED_TABLES}


def test_guard_checks_both_tables_on_any_backend() -> None:
    assert [t.table for t in PROTECTED_TABLES] == ["audit_auditevent", TABLE]
    if not IS_POSTGRES:
        assert find_append_only_problems(connection) == []


@pytest.mark.skipif(IS_POSTGRES, reason="SQLite trigger removal")
def test_guard_reports_missing_platform_triggers_on_sqlite() -> None:
    with connection.cursor() as cur:
        cur.execute("DROP TRIGGER audit_platformauditevent_no_replace")
    assert find_append_only_problems(connection) == [
        "trigger audit_platformauditevent_no_replace is missing"
    ]


# ---- no view, serializer or other code can expose the log by accident -------------------------

# No production file outside audit/ is exempt. config/settings.py holds the label string
# "audit.PlatformAuditEvent" in TENANT_EXEMPT_MODELS: exactly that literal is blanked before
# scanning (it must occur once); every other mention in the file still fails the test.
PLATFORM_FRAGMENTS = ("platformaudit", "platform_audit", "read_as_platform_operator")
PLATFORM_PRIVATE = ("internal_reads", "_allow_platform_write", "_platform_write_allowed")


def _static_str(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _static_str(node.left), _static_str(node.right)
        if left is not None and right is not None:
            return left + right
    if isinstance(node, ast.JoinedStr):
        parts = [_static_str(v) for v in node.values]
        return "".join(p if p is not None else "{}" for p in parts)
    return None


def platform_mention_offenders(source: str, rel: str) -> list[str]:
    """Any mention of the platform log model, manager, reader or write gate in `source`.

    A TRIPWIRE for static forms (names, attributes, imports, string constants including
    concatenation and f-strings). Dynamic construction is out of reach, but reaching a model
    class dynamically already trips the get_model/importlib bans in test_membership_ban.py.
    """
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        line = getattr(node, "lineno", 0)
        names: list[str] = []
        if isinstance(node, ast.Name):
            names.append(node.id)
        elif isinstance(node, ast.Attribute):
            names.append(node.attr)
        elif isinstance(node, ast.alias):
            names.extend([node.name, node.asname or ""])
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.append(node.name)
        elif isinstance(node, ast.arg | ast.keyword):
            names.append(node.arg or "")
        text = _static_str(node)
        if text is not None:
            names.append(text)
        for name in names:
            lowered = name.lower()
            if any(f in lowered for f in PLATFORM_FRAGMENTS) or any(
                p in name for p in PLATFORM_PRIVATE
            ):
                found.append(f"{rel}:{line} {name!r}")
    return found


def _blank_settings_label(rel: str, source: str) -> str:
    if rel == "config/settings.py":
        assert source.count(SETTINGS_LABEL_LITERAL) == 1
        return source.replace(SETTINGS_LABEL_LITERAL, '""')
    return source


def test_nothing_outside_audit_names_the_platform_log() -> None:
    offenders: list[str] = []
    for rel, source in production_sources():
        if rel.startswith("audit/"):
            continue
        offenders += platform_mention_offenders(_blank_settings_label(rel, source), rel)
    assert offenders == []


def test_the_settings_mention_is_only_the_exempt_label() -> None:
    """Pins the single exempt literal, for platform AND tenant-log names."""
    source = dict(production_sources())["config/settings.py"]
    assert source.count(SETTINGS_LABEL_LITERAL) == 1
    blanked = _blank_settings_label("config/settings.py", source)
    assert platform_mention_offenders(blanked, "config/settings.py") == []
    assert _event_construction_offenders(blanked, "config/settings.py") == []
    for node in ast.walk(ast.parse(source)):
        text = _static_str(node)
        if text is not None and "auditevent" in text.lower():
            assert text == "audit.PlatformAuditEvent"


def test_inside_audit_only_the_core_modules_name_the_model() -> None:
    """No audit view, serializer or helper module may name the platform log."""
    allowed = {
        "audit/models.py",
        "audit/services.py",
        "audit/checks.py",
        "audit/context.py",
        "audit/exceptions.py",
    }
    named = {
        rel
        for rel, source in production_sources()
        if rel.startswith("audit/") and platform_mention_offenders(source, rel)
    }
    assert named <= allowed


@pytest.mark.parametrize(
    "snippet",
    [
        "from audit.models import PlatformAuditEvent",
        "from audit import models\nmodels.PlatformAuditEvent.objects.all()",
        "class S(ModelSerializer):\n    class Meta:\n        model = PlatformAuditEvent",
        "from audit.models import PlatformAuditEvent as Evt",
        "apps.get_model('audit.PlatformAuditEvent')",
        "apps.get_model('audit', 'platformauditevent')",
        "apps.get_model('audit', 'Platform' + 'AuditEvent')",
        "PlatformAuditEvent.objects.read_as_platform_operator(operator=u)",
        "qs.read_as_platform_operator(operator=u)",
        "from audit.context import _allow_platform_write",
        "PlatformAuditManager()",
        "x = M._base_manager\nx.internal_reads",
        "def platform_audit_view(request): ...",
    ],
)
def test_platform_mention_ban_detects_evasions(snippet: str) -> None:
    assert platform_mention_offenders(snippet, "x.py") != []


def test_platform_mention_ban_ignores_unrelated_code() -> None:
    assert platform_mention_offenders("AuditEvent.objects.count()\nx = 'audit'", "x.py") == []
    # the write service is meant to be called from other apps
    assert platform_mention_offenders("record_platform_event(event_type='a.b')", "x.py") == []
    assert platform_mention_offenders("def platform(): ...\nplatform_name = 1", "x.py") == []


def test_construction_ban_covers_the_platform_model() -> None:
    assert _event_construction_offenders("PlatformAuditEvent(event_type='a.b')", "x.py") != []
    assert _event_construction_offenders("PlatformAuditEvent.objects.count()", "x.py") == []


def test_tenant_events_and_platform_events_are_separate_tables(tenant: Tenant, user: User) -> None:
    with tenant_context(tenant):
        record_event(event_type="a.b", actor=user)
    record_platform_event(event_type="c.d", actor=user)
    assert AuditEvent.objects.all_tenants().count() == 1
    op = User.objects.create_superuser("o2@example.com", "pw")
    assert PlatformAuditEvent.objects.read_as_platform_operator(operator=op).count() == 1
