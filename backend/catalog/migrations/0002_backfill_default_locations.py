from __future__ import annotations

from typing import Any

from django.db import migrations


def backfill(apps: Any, schema_editor: Any) -> None:
    """Give tenants that predate this app their default Location (FR-B5)."""
    tenant_model = apps.get_model("tenants", "Tenant")
    location_model = apps.get_model("catalog", "Location")
    for tenant in tenant_model.objects.all():
        if not location_model._base_manager.filter(tenant_id=tenant.pk, is_default=True).exists():
            location_model._base_manager.create(
                tenant_id=tenant.pk, code="MAIN", name="Main", is_default=True
            )


class Migration(migrations.Migration):
    dependencies = [("catalog", "0001_initial")]
    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
