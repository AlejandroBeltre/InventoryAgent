from django.http import HttpRequest, JsonResponse
from django.urls import path
from tenants.context import get_current_tenant_or_none

from .models import Widget


def widgets(_: HttpRequest) -> JsonResponse:
    return JsonResponse({"names": sorted(w.name for w in Widget.objects.all())})


def boom(_: HttpRequest) -> JsonResponse:
    assert get_current_tenant_or_none() is not None
    raise RuntimeError("boom")


urlpatterns = [path("widgets/", widgets), path("boom/", boom)]
