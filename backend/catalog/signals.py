from __future__ import annotations

from typing import Any

from django.db.models.signals import post_save
from django.dispatch import receiver
from tenants.models import Tenant

from .services import ensure_default_location


@receiver(post_save, sender=Tenant, dispatch_uid="catalog_default_location")
def create_default_location(
    sender: type[Tenant], instance: Tenant, created: bool, raw: bool = False, **kwargs: Any
) -> None:
    """Give every new tenant its default Location (FR-B5). Exceptions propagate."""
    if created and not raw:
        ensure_default_location(instance)
