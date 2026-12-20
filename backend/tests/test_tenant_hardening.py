"""Security-review fixes for S1-05: foreign keys, system checks, guards, integration."""

import ast
from pathlib import Path
from typing import Any

import pytest
from accounts.models import Membership, User
from django.core.management import call_command
from django.db import IntegrityError, models, transaction
from django.db.models import F, Value
from django.test import Client
from django.test.utils import isolate_apps
from tenants.checks import check_model_classified, check_tenant_owned_model
from tenants.context import get_current_tenant_or_none, tenant_context
from tenants.exceptions import TenantContextMissing, TenantMismatch, TenantScopingError
from tenants.models import Tenant, TenantManager, TenantOwnedModel

from tests.testapp.models import Part, Widget

pytestmark = pytest.mark.django_db

BACKEND = Path(__file__).resolve().parent.parent


@pytest.fixture
def tenant_a() -> Tenant:
    return Tenant.objects.create(name="A", slug="a")


@pytest.fixture
def tenant_b() -> Tenant:
    return Tenant.objects.create(name="B", slug="b")


@pytest.fixture
def wb(tenant_b: Tenant) -> Widget:
    with tenant_context(tenant_b):
        widget: Widget = Widget.objects.create(name="wb")
    return widget


# ---- F1: foreign keys -------------------------------------------------------


def test_create_with_foreign_fk_id_rejected(tenant_a: Tenant, wb: Widget) -> None:
    with tenant_context(tenant_a):
        with pytest.raises(TenantMismatch):
            Part.objects.create(widget_id=wb.pk, label="x")
        assert Part.objects.count() == 0


def test_create_with_foreign_fk_object_rejected(tenant_a: Tenant, wb: Widget) -> None:
    with tenant_context(tenant_a), pytest.raises(TenantMismatch):
        Part.objects.create(widget=wb, label="x")


def test_update_fk_to_foreign_id_rejected(tenant_a: Tenant, wb: Widget) -> None:
    with tenant_context(tenant_a):
        part = Part.objects.create(widget=Widget.objects.create(name="wa"), label="p")
        part.widget_id = wb.pk
        with pytest.raises(TenantMismatch):
            part.save()
        with pytest.raises(TenantMismatch):
            part.save(update_fields=["widget"])


def test_fk_to_missing_row_rejected(tenant_a: Tenant) -> None:
    with tenant_context(tenant_a), pytest.raises(TenantMismatch):
        Part.objects.create(widget_id=999999, label="x")


def test_bulk_create_and_update_validate_fk(tenant_a: Tenant, wb: Widget) -> None:
    with tenant_context(tenant_a):
        wa = Widget.objects.create(name="wa")
        with pytest.raises(TenantMismatch):
            Part.objects.bulk_create(
                [Part(widget=wa, label="ok"), Part(widget_id=wb.pk, label="x")]
            )
        assert Part.objects.count() == 0
        parts = Part.objects.bulk_create([Part(widget=wa, label="ok")])
        parts[0].widget_id = wb.pk
        with pytest.raises(TenantMismatch):
            Part.objects.bulk_update(parts, ["widget"])
        # an FK not being updated is not re-validated
        parts[0].label = "renamed"
        Part.objects.bulk_update(parts, ["label"])


def test_valid_fk_allowed(tenant_a: Tenant) -> None:
    with tenant_context(tenant_a):
        wa = Widget.objects.create(name="wa")
        assert Part.objects.create(widget=wa, label="p").widget_id == wa.pk


def test_joins_never_expose_other_tenants_rows(
    tenant_a: Tenant, tenant_b: Tenant, wb: Widget
) -> None:
    with tenant_context(tenant_a):
        Part.objects.create(widget=Widget.objects.create(name="wa"), label="pa")
    with tenant_context(tenant_b):
        Part.objects.create(widget=wb, label="pb")
        assert [p.widget.name for p in Part.objects.select_related("widget")] == ["wb"]
        assert list(Part.objects.annotate(n=F("widget__name")).values_list("n", flat=True)) == [
            "wb"
        ]
        assert Part.objects.filter(widget__name="wa").count() == 0
        assert Part.objects.filter(widget__name="wb").count() == 1


# ---- query methods (Done-when: every query is scoped) -------------------------


def test_each_query_method_is_scoped(tenant_a: Tenant, tenant_b: Tenant) -> None:
    with tenant_context(tenant_a):
        wa = Widget.objects.create(name="wa")
        Part.objects.create(widget=wa, label="pa")
    with tenant_context(tenant_b):
        mine = Widget.objects.create(name="wb")
        assert list(Widget.objects.exclude(name="zzz")) == [mine]
        assert list(Widget.objects.values_list("name", flat=True)) == ["wb"]
        assert list(Widget.objects.values("name")) == [{"name": "wb"}]
        assert Widget.objects.in_bulk([wa.pk, mine.pk]) == {mine.pk: mine}
        assert list(Widget.objects.iterator()) == [mine]
        assert Widget.objects.aggregate(n=models.Count("id"))["n"] == 1
        assert Widget.objects.count() == 1
        assert Widget.objects.filter(name="wa").union(Widget.objects.filter(name="wb")).count() == 1
        assert list(Widget.objects.prefetch_related("parts")) == [mine]
        assert Part.objects.count() == 0
        assert Widget.objects.get_or_create(name="wa")[0].pk != wa.pk


def test_extra_is_refused(tenant_a: Tenant) -> None:
    with tenant_context(tenant_a), pytest.raises(TenantScopingError):
        Widget.objects.extra(select={"x": "1"})
    with tenant_context(tenant_a), pytest.raises(TenantScopingError):
        Widget.objects.filter(name="a").extra(select={"x": "1"})


# ---- F3: escape hatch -------------------------------------------------------


def test_all_tenants_on_related_manager_refused(tenant_a: Tenant) -> None:
    with tenant_context(tenant_a):
        wa = Widget.objects.create(name="wa")
        with pytest.raises(TenantScopingError):
            wa.parts.all_tenants()


def test_all_tenants_cannot_reassign_tenant(tenant_a: Tenant, tenant_b: Tenant) -> None:
    with tenant_context(tenant_a):
        Widget.objects.create(name="wa")
    with pytest.raises(TenantScopingError):
        Widget.objects.all_tenants().update(tenant=tenant_b)
    with pytest.raises(TenantScopingError):
        Widget.objects.all_tenants().update(tenant_id=tenant_b.pk)


# Call sites allowed to bypass scoping, as "relative/path.py". Each entry needs a
# justification in the PR that adds it.
UNSCOPED_ALLOWLIST: set[str] = {
    "core/health.py",  # connection.cursor() runs SELECT 1; touches no tenant data
    # NFR-4 guard: read-only catalog queries (has_table_privilege, pg_trigger, SHOW); it
    # reads no tenant rows and runs only under `check --deploy`.
    "audit/checks.py",
}
BANNED_ATTRS = {"all_tenants", "extra", "cursor"}
BANNED_NAMES = {"RawSQL", "RawQuerySet"}


def _production_sources() -> list[Path]:
    skip = {"tests", "migrations", ".venv", "__pycache__", "venv"}
    return [p for p in BACKEND.rglob("*.py") if not skip & set(p.relative_to(BACKEND).parts)]


def test_no_unscoped_call_sites_outside_allowlist() -> None:
    """Names the escape hatches (all_tenants, extra, cursor, RawSQL) so each use is reviewed."""
    offenders: list[str] = []
    for path in _production_sources():
        rel = path.relative_to(BACKEND).as_posix()
        if rel in UNSCOPED_ALLOWLIST:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in BANNED_ATTRS:
                    offenders.append(f"{rel}:{node.lineno} .{node.func.attr}(")
            if isinstance(node, ast.Name) and node.id in BANNED_NAMES:
                offenders.append(f"{rel}:{node.lineno} {node.id}")
            if isinstance(node, ast.Attribute) and node.attr in BANNED_NAMES:
                offenders.append(f"{rel}:{node.lineno} {node.attr}")
    assert offenders == []


# ---- S1-07 F2: Membership/User are unscoped, so only accounts/ may touch them ----

ACCOUNT_MODELS = {"Membership", "User"}


def _account_access_offenders(source: str, rel: str) -> list[str]:
    """Direct use of the unscoped account models: `.objects`, `.memberships`, construction."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute):
            base = node.value
            if node.attr == "objects" and (
                (isinstance(base, ast.Name) and base.id in ACCOUNT_MODELS)
                or (
                    isinstance(base, ast.Call)
                    and isinstance(base.func, ast.Name)
                    and base.func.id == "get_user_model"
                )
            ):
                found.append(f"{rel}:{node.lineno} direct .objects on an account model")
            if node.attr in {"memberships", "_default_manager", "_base_manager"} and (
                node.attr == "memberships"
                or (isinstance(base, ast.Name) and base.id in ACCOUNT_MODELS)
            ):
                found.append(f"{rel}:{node.lineno} .{node.attr}")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "Membership"
        ):
            found.append(f"{rel}:{node.lineno} Membership(...) constructed")
    return found


def test_account_models_only_used_inside_accounts_app() -> None:
    """Outside accounts/, use user.get_active_membership() or in_current_tenant()."""
    offenders: list[str] = []
    for path in _production_sources():
        rel = path.relative_to(BACKEND).as_posix()
        if rel.startswith("accounts/"):
            continue
        offenders += _account_access_offenders(path.read_text(encoding="utf-8"), rel)
    assert offenders == []


@pytest.mark.parametrize(
    "snippet",
    [
        "Membership.objects.all()",
        "User.objects.get(pk=1)",
        "get_user_model().objects.all()",
        "Membership(user=u, role='admin')",
        "u.memberships.all()",
    ],
)
def test_account_ban_detects_offenders(snippet: str) -> None:
    assert _account_access_offenders(snippet, "x.py") != []


# ---- F2: system checks ------------------------------------------------------


def test_real_project_passes_system_check() -> None:
    call_command("check")


def _ids(errors: list[Any]) -> list[str]:
    return [e.id for e in errors]


@isolate_apps("tests.testapp")
def test_check_rejects_unscoped_default_manager() -> None:
    class Bad(TenantOwnedModel):
        plain = models.Manager()  # declared first, becomes the default manager

        class Meta(TenantOwnedModel.Meta):
            app_label = "testapp"

    assert "tenants.E001" in _ids(check_tenant_owned_model(Bad))


@isolate_apps("tests.testapp")
def test_check_accepts_well_formed_model() -> None:
    class Good(TenantOwnedModel):
        objects: TenantManager[Any] = TenantManager()
        name = models.CharField(max_length=5)

        class Meta(TenantOwnedModel.Meta):
            app_label = "testapp"
            constraints = [models.UniqueConstraint(fields=["tenant", "name"], name="u")]

    assert check_tenant_owned_model(Good) == []


@isolate_apps("tests.testapp")
def test_check_rejects_implicit_m2m_and_global_unique() -> None:
    class Target(TenantOwnedModel):
        class Meta(TenantOwnedModel.Meta):
            app_label = "testapp"

    class Bad(TenantOwnedModel):
        targets = models.ManyToManyField(Target)
        code = models.CharField(max_length=5, unique=True)

        class Meta(TenantOwnedModel.Meta):
            app_label = "testapp"
            constraints = [models.UniqueConstraint(fields=["code"], name="u2")]

    ids = _ids(check_tenant_owned_model(Bad))
    assert "tenants.E002" in ids
    assert ids.count("tenants.E003") == 2


@isolate_apps("tests.testapp")
def test_check_rejects_unclassified_model() -> None:
    class Loose(models.Model):  # noqa: DJ008
        class Meta:
            app_label = "testapp"

    assert _ids(check_model_classified(Loose, [])) == ["tenants.E004"]
    assert check_model_classified(Loose, ["testapp.Loose"]) == []


# ---- F7: real middleware stack ----------------------------------------------


def test_middleware_order_in_settings(settings: Any) -> None:
    mw = list(settings.MIDDLEWARE)
    tenant_idx = mw.index("tenants.middleware.TenantMiddleware")
    assert tenant_idx > mw.index("django.contrib.auth.middleware.AuthenticationMiddleware")
    assert tenant_idx > mw.index("django.contrib.sessions.middleware.SessionMiddleware")


@pytest.fixture
def stack(settings: Any) -> dict[str, Tenant]:
    """Two tenants with one widget each; users a and b are members of tenants a and b."""
    settings.ROOT_URLCONF = "tests.testapp.urls"
    tenants = {n: Tenant.objects.create(name=n, slug=n) for n in ("a", "b")}
    for n, t in tenants.items():
        with tenant_context(t):
            Widget.objects.create(name=f"w-{n}")
    for n, t in tenants.items():
        Membership.objects.create(
            user=User.objects.create_user(f"{n}@example.com", "pw"), tenant=t, role="viewer"
        )
    return tenants


def test_integration_each_user_sees_only_own_tenant(stack: dict[str, Tenant]) -> None:
    for name in ("a", "b"):
        client = Client()
        client.force_login(User.objects.get(email=f"{name}@example.com"))
        assert client.get("/widgets/").json() == {"names": [f"w-{name}"]}
    assert get_current_tenant_or_none() is None


def test_integration_anonymous_fails_loudly(stack: dict[str, Tenant]) -> None:
    with pytest.raises(TenantContextMissing):
        Client().get("/widgets/")


def test_integration_context_cleared_after_view_exception(stack: dict[str, Tenant]) -> None:
    client = Client()
    client.force_login(User.objects.get(email="a@example.com"))
    with pytest.raises(RuntimeError):
        client.get("/boom/")
    assert get_current_tenant_or_none() is None


# ---- N1: FK targets in QuerySet.update ----------------------------------------


def test_scoped_update_foreign_fk_id_refused(tenant_a: Tenant, wb: Widget) -> None:
    with tenant_context(tenant_a):
        part = Part.objects.create(widget=Widget.objects.create(name="wa"), label="p")
        with pytest.raises(TenantMismatch):
            Part.objects.filter(pk=part.pk).update(widget_id=wb.pk)
        with pytest.raises(TenantMismatch):
            Part.objects.filter(pk=part.pk).update(widget=wb.pk)


def test_scoped_update_foreign_fk_object_refused(tenant_a: Tenant, wb: Widget) -> None:
    with tenant_context(tenant_a):
        part = Part.objects.create(widget=Widget.objects.create(name="wa"), label="p")
        with pytest.raises(TenantMismatch):
            Part.objects.filter(pk=part.pk).update(widget=wb)
        part.refresh_from_db()
        assert part.widget.name == "wa"


def test_scoped_update_own_fk_allowed(tenant_a: Tenant) -> None:
    with tenant_context(tenant_a):
        w1 = Widget.objects.create(name="w1")
        w2 = Widget.objects.create(name="w2")
        part = Part.objects.create(widget=w1, label="p")
        assert Part.objects.filter(pk=part.pk).update(widget_id=w2.pk) == 1
        assert Part.objects.filter(pk=part.pk).update(widget=w1) == 1
        assert Part.objects.get(pk=part.pk).widget_id == w1.pk
        assert Part.objects.filter(pk=part.pk).update(label="renamed") == 1


def test_scoped_update_fk_none_passes_validation(tenant_a: Tenant) -> None:
    # Part.widget is not nullable, so the database rejects None; validation must not.
    with tenant_context(tenant_a):
        part = Part.objects.create(widget=Widget.objects.create(name="w"), label="p")
        with pytest.raises(IntegrityError):
            Part.objects.filter(pk=part.pk).update(widget=None)


def test_scoped_update_fk_expression_refused(tenant_a: Tenant) -> None:
    with tenant_context(tenant_a):
        part = Part.objects.create(widget=Widget.objects.create(name="w"), label="p")
        with pytest.raises(TenantScopingError):
            Part.objects.filter(pk=part.pk).update(widget_id=F("id"))
        with pytest.raises(TenantScopingError):
            Part.objects.filter(pk=part.pk).update(widget=Value(1))


def test_unscoped_update_fk_refused(tenant_a: Tenant, wb: Widget) -> None:
    with tenant_context(tenant_a):
        part = Part.objects.create(widget=Widget.objects.create(name="wa"), label="p")
        own = part.widget
    qs = Part.objects.all_tenants().filter(pk=part.pk)
    with pytest.raises(TenantScopingError):
        qs.update(widget_id=wb.pk)
    with pytest.raises(TenantScopingError):
        qs.update(widget=wb)
    with pytest.raises(TenantScopingError):
        qs.update(widget=own)  # no tenant to validate against, so even own ids are refused
    with pytest.raises(TenantScopingError):
        qs.update(widget_id=F("id"))
    assert qs.update(label="system") == 1
    with pytest.raises(IntegrityError):
        qs.update(widget=None)


# ---- N2: bulk_update on FK columns fails closed ---------------------------------


def test_bulk_update_of_own_tenant_fk_is_refused(tenant_a: Tenant) -> None:
    """Pins current behaviour: bulk_update(..., ["widget"]) raises even for a valid FK.

    Django's bulk_update calls update() with a Case expression, and update() refuses
    expressions on FK fields (N1). It fails closed. The Sprint 2 import task must use
    save() for FK columns, or lift this restriction deliberately with a security
    re-review. Non-FK fields are unaffected.
    """
    with tenant_context(tenant_a):
        w1 = Widget.objects.create(name="w1")
        w2 = Widget.objects.create(name="w2")
        parts = Part.objects.bulk_create([Part(widget=w1, label="p")])
        parts[0].widget = w2
        # bulk_update uses atomic(savepoint=False); wrap so the test transaction survives.
        with pytest.raises(TenantScopingError), transaction.atomic():
            Part.objects.bulk_update(parts, ["widget"])
        assert Part.objects.get(pk=parts[0].pk).widget_id == w1.pk
        parts[0].label = "renamed"
        assert Part.objects.bulk_update(parts, ["label"]) == 1
        assert Part.objects.get(pk=parts[0].pk).label == "renamed"
