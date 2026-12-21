"""Test-only URL conf for the harness meta-tests (swapped in via settings.ROOT_URLCONF)."""

from django.urls import path
from rest_framework.routers import DefaultRouter

from . import api

router = DefaultRouter()
router.register("widgets", api.WidgetViewSet, basename="widget")
router.register("leaky-widgets", api.LeakyWidgetViewSet, basename="leaky-widget")
router.register("update-leak-widgets", api.UpdateLeakWidgetViewSet, basename="update-leak-widget")

urlpatterns = [
    *router.urls,
    path("public/", api.public, name="public"),
    path("token-guarded/", api.TokenWidgetsGuarded.as_view(), name="token-guarded"),
    path("token-bare/", api.TokenWidgetsBare.as_view(), name="token-bare"),
    path(
        "token-bare-explicit/",
        api.TokenWidgetsBareExplicit.as_view(),
        name="token-bare-explicit",
    ),
    path("token-forgot/", api.TokenWidgetsForgotPermission.as_view(), name="token-forgot"),
    path("tenant-probe/", api.TenantProbe.as_view(), name="tenant-probe"),
    path("new-endpoint/", api.unregistered, name="new-endpoint"),
]
