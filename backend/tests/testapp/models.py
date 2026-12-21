from __future__ import annotations

from django.db import models
from tenants.models import TenantOwnedModel


class Widget(TenantOwnedModel):
    name = models.CharField(max_length=50)

    class Meta(TenantOwnedModel.Meta):
        abstract = False


class Part(TenantOwnedModel):
    widget = models.ForeignKey(Widget, on_delete=models.CASCADE, related_name="parts")
    widget_id: int
    label = models.CharField(max_length=50)

    class Meta(TenantOwnedModel.Meta):
        abstract = False
