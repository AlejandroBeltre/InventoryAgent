from __future__ import annotations

from typing import Any

from django.db import migrations


def backfill(apps: Any, schema_editor: Any) -> None:
    """Give tenants that predate this app their own row, with nothing set."""
    settings_model = apps.get_model("policies", "PolicySettings")
    for tenant in apps.get_model("tenants", "Tenant").objects.all():
        rows = settings_model._base_manager.filter(tenant_id=tenant.pk, category=None)
        if not rows.exists():
            settings_model._base_manager.create(tenant_id=tenant.pk)


class Migration(migrations.Migration):
    dependencies = [("policies", "0001_initial")]
    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
