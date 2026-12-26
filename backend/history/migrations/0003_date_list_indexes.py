"""Date indexes for the history lists (S2-23, review finding L1 of S2-04).

A list filtered only by a date range had no usable index: it scanned and sorted the table. Each
index is (tenant, date, id), the filter and the order of those lists. A plain CREATE INDEX blocks
writes to the table while it builds, which is fine before the first deploy.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0005_decimal_quantities"),
        ("history", "0002_decimal_quantities"),
        ("tenants", "0002_mfa"),
    ]

    operations = [
        migrations.AddIndex(
            model_name="purchase",
            index=models.Index(fields=["tenant", "ordered_date", "id"], name="purchase_date_idx"),
        ),
        migrations.AddIndex(
            model_name="sale",
            index=models.Index(fields=["tenant", "date", "id"], name="sale_date_idx"),
        ),
        migrations.AddIndex(
            model_name="stockadjustment",
            index=models.Index(fields=["tenant", "date", "id"], name="stockadjustment_date_idx"),
        ),
        migrations.AddIndex(
            model_name="stockoutperiod",
            index=models.Index(
                fields=["tenant", "start_date", "id"], name="stockout_start_date_idx"
            ),
        ),
        migrations.AddIndex(
            model_name="stockrecord",
            index=models.Index(fields=["tenant", "as_of_date", "id"], name="stockrecord_date_idx"),
        ),
    ]
