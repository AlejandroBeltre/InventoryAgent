"""Celery tasks of the proposals. The work is in expiry.py."""

from __future__ import annotations

import logging

from celery import shared_task
from tenants.context import tenant_context
from tenants.models import Tenant

from .expiry import ExpiryFailed, expire_overdue

logger = logging.getLogger(__name__)


@shared_task(name="proposals.expire")
def expire_proposals() -> int:
    """Every tenant, every hour. Returns how many proposals expired."""
    expired = 0
    failed = 0
    for tenant in Tenant.objects.order_by("pk"):
        try:
            with tenant_context(tenant):
                expired += expire_overdue()
        except Exception as exc:  # the other tenants still get theirs
            failed += 1
            logger.error("proposal expiry of tenant %s failed: %s", tenant.pk, type(exc).__name__)
    if failed:
        raise ExpiryFailed(f"{failed} tenants")
    return expired
