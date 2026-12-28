"""The reference of an order that was placed with the supplier, and the stored PDFs (S5-08)."""

from typing import Any

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from forecasts.migrations._never_changes import never_changes_trigger


def refuse_to_lose_records(apps: Any, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Going back drops both tables, which are a permanent record."""
    for name in ("Placement", "OrderDocument"):
        if apps.get_model("proposals", name)._base_manager.exists():
            raise RuntimeError(f"Refusing to reverse: it would erase the records of {name}.")


class Migration(migrations.Migration):
    dependencies = [
        ("proposals", "0009_cancellation"),
        ("tenants", "0006_exchange_rate"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="OrderDocument",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "state",
                    models.CharField(
                        choices=[("approved", "approved"), ("ordered", "ordered")],
                        max_length=20,
                    ),
                ),
                ("language", models.CharField(max_length=5)),
                ("file_name", models.CharField(max_length=100)),
                ("sha256", models.CharField(max_length=64)),
                ("created_at", models.DateTimeField()),
                (
                    "approval",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="documents",
                        to="proposals.approval",
                    ),
                ),
                (
                    "created_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "proposal",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="documents",
                        to="proposals.proposal",
                    ),
                ),
                (
                    "tenant",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="tenants.tenant",
                    ),
                ),
            ],
            options={
                "ordering": ["id"],
                "abstract": False,
                "base_manager_name": "objects",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("tenant", "file_name"), name="uniq_orderdocument_file"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("state__in", ["approved", "ordered"])),
                        name="orderdocument_state_valid",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="Placement",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("order_reference", models.CharField(max_length=100)),
                ("content_hash", models.CharField(max_length=80)),
                ("placed_at", models.DateTimeField()),
                (
                    "placed_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "proposal",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="placements",
                        to="proposals.proposal",
                    ),
                ),
                (
                    "tenant",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="tenants.tenant",
                    ),
                ),
            ],
            options={
                "ordering": ["id"],
                "abstract": False,
                "base_manager_name": "objects",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("tenant", "proposal"), name="uniq_placement_proposal"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("content_hash", ""), _negated=True),
                            models.Q(("order_reference", ""), _negated=True),
                        ),
                        name="placement_hash_and_reference",
                    ),
                ],
            },
        ),
        never_changes_trigger("proposals_orderdocument"),
        never_changes_trigger("proposals_placement"),
        # Last, so that it runs first on the way back.
        migrations.RunPython(migrations.RunPython.noop, refuse_to_lose_records),
    ]
