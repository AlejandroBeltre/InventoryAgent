"""Test-only DRF views used to exercise the cross-tenant harness itself."""

from __future__ import annotations

from typing import Any

from accounts.permissions import require
from accounts.roles import Action
from django.db.models import QuerySet
from django.http import HttpRequest, JsonResponse
from rest_framework import serializers, viewsets
from rest_framework.authentication import BaseAuthentication
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView
from tenants.api import TenantContextMixin

from .models import Part, Widget


class WidgetSerializer(serializers.ModelSerializer[Widget]):
    class Meta:
        model = Widget
        fields = ["id", "name"]


class WidgetViewSet(TenantContextMixin, viewsets.ModelViewSet[Widget]):
    """Correct: tenant-scoped queryset, role permissions (read: VIEW, write: EDIT_DATA)."""

    serializer_class = WidgetSerializer

    def get_permissions(self) -> list[BasePermission]:
        action = (
            Action.VIEW if self.request.method in ("GET", "HEAD", "OPTIONS") else Action.EDIT_DATA
        )
        return [require(action)()]

    def get_queryset(self) -> QuerySet[Widget]:
        qs: QuerySet[Widget] = Widget.objects.all()
        return qs


class LeakyWidgetViewSet(WidgetViewSet):
    """Deliberately broken: reads through the unscoped manager. The harness must flag it."""

    def get_queryset(self) -> QuerySet[Widget]:
        qs: QuerySet[Widget] = Widget.objects.all_tenants()
        return qs


class UpdateLeakWidgetViewSet(WidgetViewSet):
    """Deliberately broken: writes to ANY tenant's row with QuerySet.update(), which
    bypasses the model's save() guard. Only the harness's before/after snapshot sees it."""

    def update(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        Widget.objects.all_tenants().filter(pk=kwargs["pk"]).update(name="hijacked")
        return Response({"ok": True})

    def partial_update(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        return self.update(request, *args, **kwargs)


class TokenHeaderAuthentication(BaseAuthentication):
    """Minimal non-session auth: `Authorization: Test-Token <user email>`.

    Stands in for DRF token / JWT auth. Django's own request.user stays anonymous
    for these requests, which is exactly the case TenantMiddleware cannot see.
    """

    def authenticate(self, request: Request) -> tuple[Any, None] | None:
        from accounts.models import User

        header = request.headers.get("Authorization", "")
        if not header.startswith("Test-Token "):
            return None
        return (User.objects.get(email=header.removeprefix("Test-Token ")), None)


class TokenWidgetsGuarded(APIView):
    """Token auth plus the role permission: must be denied (no tenant context is set)."""

    authentication_classes = [TokenHeaderAuthentication]
    permission_classes = [require(Action.VIEW)]
    ran = 0

    def get(self, request: Request) -> JsonResponse:
        type(self).ran += 1
        return JsonResponse({"names": [w.name for w in Widget.objects.all()]})


class TokenWidgetsBare(APIView):
    """Token auth and NO permission_classes (a view that forgot its permission).

    Option B (S2-01): the DRF default, TenantRequired, refuses it with a clean 403 because
    this view does not use the tenant mixin, so no tenant is set. The body never runs.
    """

    authentication_classes = [TokenHeaderAuthentication]
    ran = 0

    def get(self, request: Request) -> JsonResponse:
        type(self).ran += 1
        return JsonResponse({"names": [w.name for w in Widget.objects.all()]})


class TokenWidgetsBareExplicit(APIView):
    """Token auth, explicit IsAuthenticated, and NO tenant mixin: bypasses both safeguards.

    This is the one remaining way to reach a tenant query with no tenant. It still fails
    loudly (TenantContextMissing, no data), and the enumeration test in test_auth_api.py
    forbids such a view in the real URL conf.
    """

    authentication_classes = [TokenHeaderAuthentication]
    permission_classes = [IsAuthenticated]
    ran = 0

    def get(self, request: Request) -> JsonResponse:
        type(self).ran += 1
        return JsonResponse({"names": [w.name for w in Widget.objects.all()]})


class TokenWidgetsForgotPermission(TenantContextMixin, APIView):
    """Token auth, the tenant mixin (option C), and NO permission_classes (option B)."""

    authentication_classes = [TokenHeaderAuthentication]
    ran = 0

    def get(self, request: Request) -> JsonResponse:
        type(self).ran += 1
        return JsonResponse({"names": [w.name for w in Widget.objects.all()]})


class TenantProbe(TenantContextMixin, APIView):
    """Reports the tenant visible inside the view, and can raise (option C reset tests)."""

    authentication_classes = [TokenHeaderAuthentication]
    permission_classes = [IsAuthenticated]  # tenant-optional: runs for tenantless users too

    def get(self, request: Request) -> JsonResponse:
        from tenants.context import get_current_tenant_or_none

        tenant = get_current_tenant_or_none()
        if request.query_params.get("boom"):
            raise RuntimeError("boom inside the view")
        return JsonResponse({"tenant": tenant.slug if tenant is not None else None})


def public(_: HttpRequest) -> JsonResponse:
    return JsonResponse({"ok": True})


def unregistered(_: HttpRequest) -> JsonResponse:
    return JsonResponse({"ok": True})


# ---- S2-03 harness meta-tests: paginated views and a foreign-key resource -----------------------


class WidgetPagination(PageNumberPagination):
    page_size = 25
    page_size_query_param = "page_size"
    max_page_size = 100


class PagedWidgetViewSet(WidgetViewSet):
    """Correct and paginated (`count`, `next`, `previous`, `results`)."""

    pagination_class = WidgetPagination
    ordering = ["id"]

    def get_queryset(self) -> QuerySet[Widget]:
        qs: QuerySet[Widget] = Widget.objects.order_by("id")
        return qs


class BoundaryLeakWidgetViewSet(PagedWidgetViewSet):
    """Deliberately broken, and ONLY at the page boundary: `X-More` says whether the all-tenant
    total exceeds the page size. Between n and n+1 rows it never changes unless n sits exactly
    on the page size, so the one-extra-row differential of S2-13 cannot see it."""

    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        response: Response = super().list(request, *args, **kwargs)
        size = self.paginator.get_page_size(request)  # type: ignore[union-attr]
        response["X-More"] = str(Widget.objects.all_tenants().count() > size)
        return response


class BoundaryAtLeastLeakWidgetViewSet(PagedWidgetViewSet):
    """Deliberately broken like BoundaryLeakWidgetViewSet, but with `>=`: the flag moves only when
    the all-tenant total goes from one short of the page size to exactly full. Page size T misses
    it (already full before the extra row); only page size T+1 sees it (S2-03 review H3)."""

    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        response: Response = super().list(request, *args, **kwargs)
        size = self.paginator.get_page_size(request)  # type: ignore[union-attr]
        response["X-Full"] = str(Widget.objects.all_tenants().count() >= size)
        return response


class CountedNotListedWidgetViewSet(PagedWidgetViewSet):
    """Deliberately broken: `count` includes the caller's rows whose name starts with `hidden-`
    but `results` leaves them out (S2-03 review H4)."""

    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        response: Response = super().list(request, *args, **kwargs)
        response.data["results"] = [
            row for row in response.data["results"] if not row["name"].startswith("hidden-")
        ]
        return response


class FilteredWidgetViewSet(PagedWidgetViewSet):
    """Correct, but its list hides rows whose name starts with `hidden-`."""

    def get_queryset(self) -> QuerySet[Widget]:
        qs: QuerySet[Widget] = Widget.objects.exclude(name__startswith="hidden-").order_by("id")
        return qs


class ScopedWidgetField(serializers.PrimaryKeyRelatedField):  # type: ignore[type-arg]
    # DRF's default message echoes the id ("Invalid pk \"7\" - object does not exist."), which
    # differs between ids; the harness flags that as an oracle only if the TEXT differs, so a
    # correct field says the same thing for every id.
    default_error_messages = {"does_not_exist": "No such widget."}

    def get_queryset(self) -> Any:
        return Widget.objects.all()


class AnyTenantWidgetField(serializers.PrimaryKeyRelatedField):  # type: ignore[type-arg]
    """Deliberately broken: accepts a widget of ANY tenant."""

    def get_queryset(self) -> Any:
        return Widget.objects.all_tenants()


class OracleWidgetField(serializers.PrimaryKeyRelatedField):  # type: ignore[type-arg]
    """Deliberately broken: another tenant's widget is answered unlike a missing one."""

    def get_queryset(self) -> Any:
        return Widget.objects.all()

    def to_internal_value(self, data: Any) -> Any:
        try:
            return super().to_internal_value(data)
        except serializers.ValidationError:
            if Widget.objects.all_tenants().filter(pk=data).exists():
                raise serializers.ValidationError("forbidden: not your widget") from None
            raise


class PartSerializer(serializers.ModelSerializer[Part]):
    widget: Any = ScopedWidgetField()

    class Meta:
        model = Part
        fields = ["id", "widget", "label"]


class LeakyPartSerializer(PartSerializer):
    widget: Any = AnyTenantWidgetField()


class OraclePartSerializer(PartSerializer):
    widget: Any = OracleWidgetField()


class PartViewSet(TenantContextMixin, viewsets.ModelViewSet[Part]):
    """Correct: a part's widget must be one of the caller's own."""

    serializer_class = PartSerializer
    pagination_class = WidgetPagination

    def get_permissions(self) -> list[BasePermission]:
        action = (
            Action.VIEW if self.request.method in ("GET", "HEAD", "OPTIONS") else Action.EDIT_DATA
        )
        return [require(action)()]

    def get_queryset(self) -> QuerySet[Part]:
        qs: QuerySet[Part] = Part.objects.order_by("id")
        return qs


class LeakyPartViewSet(PartViewSet):
    serializer_class = LeakyPartSerializer


class OraclePartViewSet(PartViewSet):
    serializer_class = OraclePartSerializer
