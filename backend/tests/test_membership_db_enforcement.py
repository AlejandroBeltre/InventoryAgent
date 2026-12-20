"""S2-15: the database refuses Membership writes made outside accounts.services.

Python guards (save, update, delete) can be skipped by raw SQL, a plain QuerySet, a
ContentType-resolved model or a plain Manager. The trigger from accounts migration
0006 cannot be skipped by any of them: it refuses INSERT, UPDATE and DELETE unless the
transaction-local flag set by service_writes() is present.

What these tests prove, per backend: the refusal on every route below, that the
service path still works, and that the flag is gone after the transaction.
PostgreSQL (CI): the flag is set_config(..., true) with the txid as value.
SQLite (local): the flag is a row in a plain table, so it proves the same code paths
but a statement on the same connection could insert that row; it is not a barrier
against someone who can run arbitrary SQL. Neither backend defends against a holder
of arbitrary SQL execution who knows the flag (PostgreSQL: set_config with the txid).
"""

from __future__ import annotations

import pytest
from accounts import services
from accounts._write_guard import FLAG_TABLE, SETTING, service_writes
from accounts.exceptions import MembershipWriteForbidden
from accounts.models import Membership, User
from django.contrib.contenttypes.models import ContentType
from django.db import DatabaseError, connection, models, transaction
from tenants.context import tenant_context
from tenants.models import Tenant

from tests.membership_helpers import member

pytestmark = pytest.mark.django_db

REFUSED = "only be written through accounts.services"


@pytest.fixture
def ta() -> Tenant:
    return Tenant.objects.create(name="A", slug="a")


def user(email: str) -> User:
    return User.objects.create_user(email, "pw-not-used-1234")


def refused() -> pytest.RaisesExc[DatabaseError]:
    return pytest.raises(DatabaseError, match=REFUSED)


def flag_visible() -> bool:
    """True when the database flag is currently set in this transaction."""
    with connection.cursor() as cur:
        if connection.vendor == "postgresql":
            cur.execute("SELECT current_setting(%s, true)", [SETTING])
            return cur.fetchone()[0] not in (None, "")
        cur.execute(f"SELECT COUNT(*) FROM {FLAG_TABLE}")  # noqa: S608
        return bool(cur.fetchone()[0])


def row(pk: int) -> tuple[str, bool, bool]:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT role, is_active, can_approve_risky FROM accounts_membership WHERE id = %s",
            [pk],
        )
        r = cur.fetchone()
    return (r[0], bool(r[1]), bool(r[2]))


def count() -> int:
    with connection.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM accounts_membership")
        return int(cur.fetchone()[0])


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE accounts_membership SET role = 'viewer' WHERE id = %s",
        "UPDATE accounts_membership SET is_active = %s WHERE id = %s",
        "UPDATE accounts_membership SET can_approve_risky = %s WHERE id = %s",
        "UPDATE accounts_membership SET created_at = created_at WHERE id = %s",
        "DELETE FROM accounts_membership WHERE id = %s",
    ],
)
def test_raw_sql_update_and_delete_refused(ta: Tenant, sql: str) -> None:
    m = member(user("a@x.com"), ta, "approver")
    params = [m.pk] if sql.count("%s") == 1 else [False, m.pk]
    before = row(m.pk)
    with refused(), transaction.atomic(), connection.cursor() as cur:
        cur.execute(sql, params)
    assert row(m.pk) == before
    assert count() == 1


def test_raw_sql_insert_refused(ta: Tenant) -> None:
    u = user("a@x.com")
    with refused(), transaction.atomic(), connection.cursor() as cur:
        cur.execute(
            "INSERT INTO accounts_membership "
            "(tenant_id, user_id, role, is_active, can_approve_risky, created_at) "
            "VALUES (%s, %s, 'admin', %s, %s, CURRENT_TIMESTAMP)",
            [ta.pk, u.pk, True, False],
        )
    assert count() == 0


def test_plain_queryset_refused(ta: Tenant) -> None:
    """QuerySet(Membership) skips the scoped manager and the Python guards."""
    m = member(user("a@x.com"), ta, "approver")
    plain: models.QuerySet[Membership] = models.QuerySet(Membership)
    with refused(), transaction.atomic():
        plain.filter(pk=m.pk).update(role="admin", can_approve_risky=False)
    with refused(), transaction.atomic():
        plain.filter(pk=m.pk).update(is_active=False)
    with refused(), transaction.atomic():
        plain.filter(pk=m.pk)._raw_delete(plain.db)
    assert row(m.pk) == ("approver", True, False)


def test_contenttype_route_refused(ta: Tenant) -> None:
    """A model class resolved through ContentType and its unguarded _base_manager."""
    m = member(user("a@x.com"), ta, "approver")
    model = ContentType.objects.get(app_label="accounts", model="membership").model_class()
    assert model is Membership
    # model._base_manager is the scoped, guarded manager here; the unguarded way in is a
    # plain QuerySet over the resolved class.
    plain: models.QuerySet[Membership] = models.QuerySet(model)
    with refused(), transaction.atomic():
        plain.filter(pk=m.pk).update(role="admin")
    with refused(), transaction.atomic():
        plain.filter(pk=m.pk)._raw_delete(plain.db)
    with refused(), transaction.atomic():
        plain.bulk_create([model(tenant_id=ta.pk, user=user("b@x.com"), role="admin")])
    with tenant_context(ta), pytest.raises(MembershipWriteForbidden):
        model._base_manager.filter(pk=m.pk).update(role="admin")
    assert row(m.pk)[0] == "approver"
    assert count() == 1


def test_plain_manager_with_model_set_refused(ta: Tenant) -> None:
    m = member(user("a@x.com"), ta, "approver")
    manager: models.Manager[Membership] = models.Manager()
    manager.model = Membership
    with refused(), transaction.atomic():
        manager.filter(pk=m.pk).update(is_active=False)
    with refused(), transaction.atomic():
        manager.bulk_create([Membership(tenant_id=ta.pk, user=user("b@x.com"), role="viewer")])
    assert row(m.pk)[1] is True
    assert count() == 1


def test_python_guards_still_refuse_first(ta: Tenant) -> None:
    m = member(user("a@x.com"), ta, "viewer")
    with tenant_context(ta), pytest.raises(MembershipWriteForbidden):
        Membership.objects.filter(pk=m.pk).update(role="admin")


def test_service_path_works_and_flag_is_gone_after(ta: Tenant) -> None:
    admin_user = user("a@x.com")
    member(admin_user, ta, "admin")
    other = user("b@x.com")
    with tenant_context(ta):
        created = services.create_membership(actor=admin_user, user=other, role="buyer")
        assert not flag_visible()
        services.change_role(actor=admin_user, membership_id=created.pk, role="viewer")
        assert not flag_visible()
        services.remove_membership(actor=admin_user, membership_id=created.pk)
    assert not flag_visible()
    assert count() == 1
    # the flag is gone: raw SQL is refused again right after a successful service call
    with refused(), transaction.atomic(), connection.cursor() as cur:
        cur.execute("UPDATE accounts_membership SET role = 'viewer'")


def test_flag_is_set_only_inside_service_writes(ta: Tenant) -> None:
    assert not flag_visible()
    with service_writes():
        assert flag_visible()
        with service_writes():  # nesting keeps it
            assert flag_visible()
        assert flag_visible()
    assert not flag_visible()


def test_flag_reset_on_exception(ta: Tenant) -> None:
    with pytest.raises(RuntimeError), service_writes():
        assert flag_visible()
        raise RuntimeError("boom")
    assert not flag_visible()
    # also when the exception is a database error that aborts the transaction
    m = member(user("a@x.com"), ta, "viewer")
    with pytest.raises(DatabaseError), service_writes(), connection.cursor() as cur:
        cur.execute("UPDATE accounts_membership SET role = 'nonsense' WHERE id = %s", [m.pk])
    assert not flag_visible()


def test_inner_exception_keeps_outer_flag_and_nothing_leaks(ta: Tenant) -> None:
    with service_writes():
        with pytest.raises(RuntimeError), service_writes():
            raise RuntimeError("inner")
        assert flag_visible()  # the outer block is still open
    assert not flag_visible()


def test_flag_does_not_cover_statements_after_the_block(ta: Tenant) -> None:
    m = member(user("a@x.com"), ta, "viewer")
    with service_writes(), connection.cursor() as cur:
        cur.execute("UPDATE accounts_membership SET is_active = %s WHERE id = %s", [False, m.pk])
    assert row(m.pk)[1] is False
    with refused(), transaction.atomic(), connection.cursor() as cur:
        cur.execute("UPDATE accounts_membership SET is_active = %s WHERE id = %s", [True, m.pk])


@pytest.mark.skipif(connection.vendor != "postgresql", reason="PostgreSQL SET LOCAL semantics")
def test_postgres_flag_is_transaction_bound(ta: Tenant) -> None:
    """A value left by a session-level SET, or a stale one, does not satisfy the trigger."""
    m = member(user("a@x.com"), ta, "viewer")
    with connection.cursor() as cur:
        cur.execute("SELECT set_config(%s, 'on', false)", [SETTING])  # session level
    with refused(), transaction.atomic(), connection.cursor() as cur:
        cur.execute("UPDATE accounts_membership SET is_active = FALSE WHERE id = %s", [m.pk])
    with connection.cursor() as cur:
        cur.execute("SELECT set_config(%s, '', false)", [SETTING])


def test_migration_0006_forward_and_back_are_vendor_checked() -> None:
    from importlib import import_module

    mod = import_module("accounts.migrations.0006_membership_service_write_triggers")

    class Fake:
        vendor = "oracle"

    class Editor:
        connection = Fake()

    with pytest.raises(NotImplementedError):
        mod.forwards(None, Editor())
    with pytest.raises(NotImplementedError):
        mod.backwards(None, Editor())
