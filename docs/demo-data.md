# Synthetic demo data

`generate_demo_data` writes the history of one demo tenant as CSV files that match the import
templates, and can create and load the tenant. It is for tests and demos. It never changes an
existing tenant.

## The two demo tenants and their seeds

| Tenant | Catalogue | Seed | End date | Contents |
|---|---|---|---|---|
| `demo-food` | `food` (Spanish names, `ALM-` SKUs) | 1 | 2026-12-20 | 24 items, 110 weeks |
| `demo-retail` | `retail` (English names, `SHP-` SKUs) | 2 | 2026-12-20 | 24 items, 110 weeks |

The same arguments always write the same bytes. A test pins this for seed 1, so a change of the
generator that alters the data is visible in its pull request. The end date is an argument, and not
"today", for the same reason. With more `--skus`, the first items stay as they were.

## Gate 1: two tenants, imported by hand

With the stack running (`docker compose up`), once for each tenant. A user belongs to one tenant, so
use a different email for each.

```
docker compose exec api python manage.py create_user food@example.com
docker compose exec api python manage.py generate_demo_data --output demo-data/food \
    --catalog food --seed 1 --end-date 2026-12-20 --language es \
    --tenant demo-food --tenant-name "Colmado Demo" --empty
docker compose exec api python manage.py bootstrap_membership --tenant demo-food --email food@example.com
docker compose exec api python manage.py mfa_enrolment_link --tenant demo-food --email food@example.com
docker compose exec api python manage.py set_tenant_currency --tenant demo-food --currency USD
```

```
docker compose exec api python manage.py create_user retail@example.com
docker compose exec api python manage.py generate_demo_data --output demo-data/retail \
    --catalog retail --seed 2 --end-date 2026-12-20 --language en \
    --tenant demo-retail --tenant-name "Demo Store" --empty
docker compose exec api python manage.py bootstrap_membership --tenant demo-retail --email retail@example.com
docker compose exec api python manage.py mfa_enrolment_link --tenant demo-retail --email retail@example.com
docker compose exec api python manage.py set_tenant_currency --tenant demo-retail --currency EUR
```

The two currencies differ so that the review shows both. Without that step the amounts appear with no
currency.

The files are then in `backend/demo-data/` on your computer (git ignores that folder). Import them in
the order of their numbers: suppliers, items, supplier parts, sales, purchases, stock. Every row is
valid; to see rejections, change a few cells first, for example a quantity to `12,5` or `1e2`, a
unit to `kilo`, a date to `31/12/2025`, or a SKU to one that does not exist.

## A tenant that is loaded already

Leave out `--empty`. The rows go through the checks of the import and are stored in one transaction
with their audit events (`demo.rows_created`, without an actor). No import job appears in the
history, because no person uploaded a file.

## Options

| Option | Default | Meaning |
|---|---|---|
| `--output` | required | Folder for the files. It must be new or empty. |
| `--seed` | required | Any whole number. |
| `--end-date` | required | Last day of the history, not in the future. |
| `--catalog` | `food` | `food` or `retail`. |
| `--skus` | 24 | From 3 to 1000, spread evenly over the three demand types. After 24 the product names repeat with a number. |
| `--weeks` | 110 | From 104 (two yearly cycles) to 520. |
| `--language` | `es` | Language of the column headers. The import accepts both. |
| `--tenant`, `--tenant-name` | none | Slug and name of a new tenant to create. |
| `--empty` | off | Create the tenant without data. |
| `--allow-production` | off | Needed when `DEBUG` is off (production, and staging too). A demo tenant's audit events can never be removed. |

If writing the files fails, for example on a full disk, no tenant is created, but files already
written stay: empty the folder before the next run.

More rows than one import accepts (50,000) are split into numbered parts.

## What the data looks like

- **Demand.** A third of the items sell steadily with a weekday pattern, a third intermittently (most
  days nothing, then several units), and a third seasonally with a yearly peak that fits the product.
- **Consistency.** Opening stock plus receipts minus sales is the stock on hand on every day.
- **Stockouts.** A third of the items of each type run out twice, because a supplier order arrives
  late: usually for 14 to 28 days, longer when the lead time is longer. Sales are zero while demand
  goes on, which is what the stockout masking has to handle. The other items rarely run out; an
  intermittent one can, for a few days, when several large sales come together.
- **Stock.** Counts on the first day and every Sunday, plus a `system` record on the day an item runs
  out and the day it is back. From these the engine derives the exact stockout days.
- **Purchases.** Received after the supplier's lead time plus up to 2 days, in whole packs and at
  least the minimum order. The last ones can still be on their way (no received date).
- **Decimals.** Items sold by weight have quantities with 3 decimals.

The generator is `engine/src/engine/synthetic.py`. It also returns the true demand, which the files
do not contain, so a backtest can compare a forecast with it.
