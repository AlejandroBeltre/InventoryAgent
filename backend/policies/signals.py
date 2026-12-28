from __future__ import annotations

from typing import Any

from django.db.models.signals import post_save
from django.dispatch import receiver
from tenants.context import tenant_context
from tenants.models import Tenant

from .models import PolicySettings, RiskSettings


@receiver(post_save, sender=Tenant, dispatch_uid="policies_tenant_settings")
def create_tenant_settings(
    sender: type[Tenant], instance: Tenant, created: bool, raw: bool = False, **kwargs: Any
) -> None:
    """Give every new tenant its own rows, with nothing set, so that there are some to edit."""
    if created and not raw:
        with tenant_context(instance):
            PolicySettings.objects.create()
            RiskSettings.objects.create()
