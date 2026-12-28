import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("policies", "0002_backfill_tenant_settings")]

    operations = [
        migrations.AddField(
            model_name="policysettings",
            name="proposal_expiry_days",
            field=models.PositiveSmallIntegerField(
                null=True,
                validators=[
                    django.core.validators.MinValueValidator(1),
                    django.core.validators.MaxValueValidator(90),
                ],
            ),
        ),
        migrations.AddConstraint(
            model_name="policysettings",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("proposal_expiry_days__isnull", True),
                    models.Q(
                        ("proposal_expiry_days__gte", 1),
                        ("proposal_expiry_days__lte", 90),
                    ),
                    _connector="OR",
                ),
                name="policysettings_proposal_expiry_range",
            ),
        ),
        migrations.AddConstraint(
            model_name="policysettings",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("proposal_expiry_days__isnull", True),
                    ("category__isnull", True),
                    _connector="OR",
                ),
                name="policysettings_proposal_expiry_tenant_only",
            ),
        ),
    ]
