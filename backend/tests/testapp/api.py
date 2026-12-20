"""Test-only DRF views used to exercise the cross-tenant harness itself."""

from __future__ import annotations

from typing import Any

from accounts.permissions import require
from accounts.roles import Action
from django.db.models import QuerySet
from django.http import HttpRequest, JsonResponse
from rest_framework import serializers, viewsets
from rest_framework.authentication import BaseAuthentication
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Widget


class WidgetSerializer(serializers.ModelSerializer[Widget]):
    class Meta:
        model = Widget
        fields = ["id", "name"]


class WidgetViewSet(viewsets.ModelViewSet[Widget]):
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
    """Token auth with only IsAuthenticated: the view body runs with no tenant set."""

    authentication_classes = [TokenHeaderAuthentication]
    permission_classes = [IsAuthenticated]
    ran = 0

    def get(self, request: Request) -> JsonResponse:
        type(self).ran += 1
        return JsonResponse({"names": [w.name for w in Widget.objects.all()]})


def public(_: HttpRequest) -> JsonResponse:
    return JsonResponse({"ok": True})


def unregistered(_: HttpRequest) -> JsonResponse:
    return JsonResponse({"ok": True})
