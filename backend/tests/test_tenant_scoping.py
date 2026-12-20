import threading
from collections.abc import Callable
from dataclasses import dataclass

import pytest
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory
from tenants.context import get_current_tenant, get_current_tenant_or_none, tenant_context
from tenants.exceptions import TenantContextMissing, TenantMismatch, TenantScopingError
from tenants.middleware import TenantMiddleware
from tenants.models import Tenant

from tests.testapp.models import Part, Widget

pytestmark = pytest.mark.django_db


@pytest.fixture
def tenant_a() -> Tenant:
    return Tenant.objects.create(name="A", slug="a")


@pytest.fixture
def tenant_b() -> Tenant:
    return Tenant.objects.create(name="B", slug="b")


def test_query_without_context_raises() -> None:
    with pytest.raises(TenantContextMissing):
        Widget.objects.all()
    with pytest.raises(TenantContextMissing):
        Widget.objects.count()


def test_save_without_context_raises(tenant_a: Tenant) -> None:
    with pytest.raises(TenantContextMissing):
        Widget(name="x", tenant=tenant_a).save()


def test_cross_tenant_isolation(tenant_a: Tenant, tenant_b: Tenant) -> None:
    with tenant_context(tenant_a):
        wa = Widget.objects.create(name="wa")
    with tenant_context(tenant_b):
        wb = Widget.objects.create(name="wb")
        assert list(Widget.objects.all()) == [wb]
        assert not Widget.objects.filter(pk=wa.pk).exists()
        with pytest.raises(Widget.DoesNotExist):
            Widget.objects.get(pk=wa.pk)
        assert Widget.objects.filter(pk=wa.pk).update(name="hacked") == 0
        assert Widget.objects.filter(pk=wa.pk).delete() == (0, {})
    with tenant_context(tenant_a):
        assert Widget.objects.get(pk=wa.pk).name == "wa"


def test_tenant_autofilled_from_context(tenant_a: Tenant) -> None:
    with tenant_context(tenant_a):
        assert Widget.objects.create(name="w").tenant_id == tenant_a.pk


def test_save_with_other_tenant_raises(tenant_a: Tenant, tenant_b: Tenant) -> None:
    with tenant_context(tenant_a):
        with pytest.raises(TenantMismatch):
            Widget.objects.create(name="w", tenant=tenant_b)
        w = Widget.objects.create(name="w")
    with tenant_context(tenant_b):
        with pytest.raises(TenantMismatch):
            w.save()
        with pytest.raises(TenantMismatch):
            w.delete()
        with pytest.raises(TenantMismatch):
            w.refresh_from_db()
    with tenant_context(tenant_a):
        w.tenant = tenant_b
        with pytest.raises(TenantMismatch):
            w.save()


def test_bulk_create_and_update(tenant_a: Tenant, tenant_b: Tenant) -> None:
    with tenant_context(tenant_a):
        made = Widget.objects.bulk_create([Widget(name="1"), Widget(name="2")])
        assert all(w.tenant_id == tenant_a.pk for w in made)
        with pytest.raises(TenantMismatch):
            Widget.objects.bulk_create([Widget(name="x", tenant=tenant_b)])
        for w in made:
            w.name += "!"
        Widget.objects.bulk_update(made, ["name"])
        assert sorted(w.name for w in Widget.objects.all()) == ["1!", "2!"]
        with pytest.raises(TenantScopingError):
            Widget.objects.bulk_update(made, ["tenant"])
        with pytest.raises(TenantScopingError):
            Widget.objects.update(tenant=tenant_b)
    with tenant_context(tenant_b):
        foreign = Widget.objects.bulk_create([Widget(name="b")])
    with tenant_context(tenant_a), pytest.raises(TenantMismatch):
        Widget.objects.bulk_update(foreign, ["name"])


def test_bulk_create_without_context_raises(tenant_a: Tenant) -> None:
    with pytest.raises(TenantContextMissing):
        Widget.objects.bulk_create([Widget(name="x", tenant=tenant_a)])


def test_related_lookups_are_scoped(tenant_a: Tenant, tenant_b: Tenant) -> None:
    with tenant_context(tenant_a):
        wa = Widget.objects.create(name="wa")
        pa = Part.objects.create(widget=wa, label="pa")
    with tenant_context(tenant_b):
        # Reverse manager and forward descriptor on a foreign object are scoped.
        assert list(wa.parts.all()) == []
        fresh = Part(pk=pa.pk, widget_id=wa.pk, label="x", tenant=tenant_b)
        with pytest.raises(Widget.DoesNotExist):
            _ = fresh.widget
    with tenant_context(tenant_a):
        assert list(wa.parts.all()) == [pa]
        assert Part.objects.get(pk=pa.pk).widget == wa


def test_all_tenants_is_the_explicit_escape_hatch(tenant_a: Tenant, tenant_b: Tenant) -> None:
    with tenant_context(tenant_a):
        Widget.objects.create(name="wa")
    with tenant_context(tenant_b):
        Widget.objects.create(name="wb")
    assert Widget.objects.all_tenants().count() == 2


def test_raw_is_refused(tenant_a: Tenant) -> None:
    with tenant_context(tenant_a), pytest.raises(TenantScopingError):
        Widget.objects.raw("select * from testapp_widget")


def test_context_restored_after_exception(tenant_a: Tenant, tenant_b: Tenant) -> None:
    with pytest.raises(RuntimeError), tenant_context(tenant_a):
        with tenant_context(tenant_b):
            raise RuntimeError("boom")
    assert get_current_tenant_or_none() is None
    with pytest.raises(TenantContextMissing):
        get_current_tenant()


def test_nested_context_restores_outer(tenant_a: Tenant, tenant_b: Tenant) -> None:
    with tenant_context(tenant_a):
        with tenant_context(tenant_b):
            assert get_current_tenant() == tenant_b
        assert get_current_tenant() == tenant_a
        with tenant_context(None), pytest.raises(TenantContextMissing):
            Widget.objects.all()


def test_unsaved_tenant_rejected() -> None:
    with pytest.raises(ValueError), tenant_context(Tenant(name="n", slug="n")):
        pass


def test_context_does_not_leak_to_other_threads(tenant_a: Tenant) -> None:
    seen: list[Tenant | None] = []
    with tenant_context(tenant_a):
        t = threading.Thread(target=lambda: seen.append(get_current_tenant_or_none()))
        t.start()
        t.join()
    assert seen == [None]


@dataclass
class FakeUser:
    is_authenticated: bool
    tenant: Tenant | None = None

    def get_active_tenant(self) -> Tenant | None:
        return self.tenant

    def get_tenant_denial_reason(self) -> str | None:
        return None if self.tenant else "no_membership"


def _call(user: object, view: Callable[[HttpRequest], HttpResponse]) -> HttpResponse:
    request = RequestFactory().get("/")
    request.user = user  # type: ignore[assignment]
    return TenantMiddleware(view)(request)


def test_middleware_sets_tenant_and_clears(tenant_a: Tenant) -> None:
    seen: list[Tenant | None] = []

    def view(_: HttpRequest) -> HttpResponse:
        seen.append(get_current_tenant_or_none())
        return HttpResponse("ok")

    _call(FakeUser(True, tenant_a), view)
    assert seen == [tenant_a]
    assert get_current_tenant_or_none() is None


def test_middleware_clears_on_exception(tenant_a: Tenant) -> None:
    def view(_: HttpRequest) -> HttpResponse:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        _call(FakeUser(True, tenant_a), view)
    assert get_current_tenant_or_none() is None


def test_middleware_no_tenant_for_anonymous() -> None:
    def view(_: HttpRequest) -> HttpResponse:
        Widget.objects.all()
        return HttpResponse("unreachable")

    with pytest.raises(TenantContextMissing):
        _call(FakeUser(False), view)


def test_middleware_tenantless_user_gets_403_and_view_never_runs() -> None:
    def view(_: HttpRequest) -> HttpResponse:
        raise AssertionError("view must not run")

    response = _call(FakeUser(True, None), view)
    assert response.status_code == 403
    assert get_current_tenant_or_none() is None


def test_middleware_hides_outer_tenant_for_anonymous(tenant_a: Tenant) -> None:
    seen: list[Tenant | None] = []

    def view(_: HttpRequest) -> HttpResponse:
        seen.append(get_current_tenant_or_none())
        return HttpResponse("ok")

    with tenant_context(tenant_a):
        _call(FakeUser(False), view)
        assert get_current_tenant() == tenant_a
    assert seen == [None]


def test_middleware_rejects_user_without_tenant_contract() -> None:
    class Bare:
        is_authenticated = True

    with pytest.raises(TypeError):
        _call(Bare(), lambda _: HttpResponse("ok"))
