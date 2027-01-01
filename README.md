# Inventory Decision Engine MVP

Multi-tenant web app that forecasts demand, proposes purchase orders, and lets a human approver release each one. The system never places an order itself. Project rules and the agent team are in `CLAUDE.md`; requirements are in `docs/SOW.md`.

This repository is public to view, not open source: see `LICENSE`. The `docs/` folder is private and is not part of the repository.

## Layout

| Path | Contents |
|---|---|
| `backend/` | Django, Django REST Framework, Celery |
| `engine/` | Pure Python forecasting and policy package (no Django imports) |
| `frontend/` | React, TypeScript, Vite |
| `docs/` | SOW, backlog, design and runbooks (private, ignored by git) |

## Run the whole stack (Docker Compose)

Requires Docker with Compose v2.

```
cp .env.example .env     # optional: compose already carries dev defaults
docker compose up --build
```

| Service | URL / port | Notes |
|---|---|---|
| `api` | http://localhost:8000 | Runs migrations on start, then the Django dev server |
| `worker` | none | Celery worker on the same image as `api`: emails and maintenance tasks |
| `worker-imports` | none | A second worker with a memory limit, for file imports only |
| `worker-forecasts` | none | A third worker, for forecast runs only |
| `beat` | none | Sends the scheduled tasks. Run exactly one |
| `web` | http://localhost:5173 | Vite dev server |
| `db` | localhost:5432 | PostgreSQL 16, user/password/db `inventory` (dev only) |
| `redis` | localhost:6379 | Celery broker and result backend |

Check it is up:

```
curl http://localhost:8000/health
# {"status": "ok", "checks": {"database": "ok", "redis": "ok"}}
```

`/health` returns HTTP 503 and names the failing dependency if the database or Redis does not answer.
The interactive API reference is at `http://localhost:8000/api/docs/`; enter an access token for an
active tenant member when prompted. The protected OpenAPI document remains at `/api/schema/`.

Stop with `docker compose down` (add `-v` to delete the database volume).

### Two database roles (audit log, NFR-4)

Compose runs migrations as the owner role `inventory` (the `migrate` service), applies the grants (the `db-grants` service), and runs the `api`, the workers and `beat` as the restricted role `inventory_app`, which can only SELECT and INSERT on the audit table. Details and the Railway steps: `docs/runbooks/audit-database-roles.md`.

The app role is created only when the database volume is first initialised. If you have a volume from before this change, run `docker compose down -v` once (this deletes the local dev database) and then `docker compose up --build`. Check the roles with `make db-check`.

## Run without Docker

Requires Python 3.12+ and Node 22+.

```
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -e "engine[dev]" -e "backend[dev]"
npm --prefix frontend install
```

Without `DATABASE_URL` the backend uses SQLite. Set `DJANGO_DEBUG=1` for local runs, or provide `DJANGO_SECRET_KEY`; settings refuse to load with neither.

To run background tasks without Docker, start one worker that reads every queue: `cd backend && celery -A config worker -Q celery,imports,forecasts`. Without `-Q`, file imports and forecast runs wait for ever in their own queues. Details: `docs/runbooks/workers.md`.

The PDFs of approved orders are stored in `ORDER_PDF_DIR`, an absolute path that only the API service needs. In development it defaults to `backend/order-pdfs/`. Without it in production, a PDF answers with an error.

## Chronos-2 (optional)

The pretrained forecasting model is off by default and in no default install or image. To use it on a machine that runs forecasts:

```
pip install --extra-index-url https://download.pytorch.org/whl/cpu -e "engine[chronos]"
hf download amazon/chronos-2 --revision 29ec3766d36d6f73f0696f85560a422f50e8498c
cd backend && python manage.py set_tenant_chronos2 --tenant <slug> --on
```

- Keep the extra index: on Linux the default build of torch brings several GB of proprietary NVIDIA libraries.
- The weights (about 480 MB) go to the Hugging Face cache (`HF_HOME`). A forecast never downloads them: without them it fails.
- The switch is per tenant, and `--off` turns it off. A tenant without it is refused the model; no other model takes its place.
- Its tests on the real weights run in the `chronos` workflow, or with `CHRONOS2_TESTS=1 pytest -k chronos2` in `engine/`.
- Time and memory on a CPU: `engine/benchmarks/chronos_cpu.py`, also as the `chronos-benchmark` workflow. Run it with `--suite client` on a server before choosing its size.

## Holidays in the forecasts

Each tenant has one country, and its forecasts may use the public holidays of that country. There is none until the operator sets it, and until then no forecast uses holidays:

```
cd backend && python manage.py set_tenant_country --tenant <slug> --country DO
```

An item uses them only if its model did better with them than without them on the item's own past weeks. The API shows the country of a run (`holiday_country`) and what each forecast used (`covariates`). The holidays come from the `holidays` package, offline.

## Exchange rates in the forecasts

Off for every tenant until the operator chooses a currency. The forecasts of that tenant may then use its rate against the euro, in the same way as the holidays: only for the items where it does better on their own past weeks.

```
cd backend && python manage.py set_tenant_exchange_rate --tenant <slug> --currency USD    # or --off
```

- The rates come from the public data service of the European Central Bank (`data-api.ecb.europa.eu`), so the worker needs access to it. The bank publishes no Dominican peso. No amount is ever converted with them.
- `celery beat` fetches them every six hours. To fetch them at once: `celery -A config call exchange_rates.fetch`.
- If the latest stored rate is more than 7 days older than the data of a run, the run goes on without the exchange rate, says so (`exchange_rate_status`) and raises an alert.
- The test against the real service runs in the `exchange-rates` workflow, or with `ECB_TESTS=1 pytest -k real_service` in `backend/`.

## Commands

```
make test    # engine, backend and frontend tests
make test-approval  # only the approval integrity suite, which is a CI check of its own
make lint    # ruff, mypy, eslint, tsc
make up      # docker compose up --build
npm --prefix frontend run e2e    # the browser test; once before it: npx playwright install chromium
```

The behaviour of the forecasting engine is pinned in `engine/tests/golden/`. When you change it on purpose, its README says how to update the files.

Demo data for tests and demos: `docs/demo-data.md`.

CI runs on pull requests only, and only the suites that the changes can affect: `.github/scripts/affected_suites.py` holds the rules, and a path without a rule runs everything. `CI result` is the check that `main` requires, on a branch that is up to date with `main`. Add a rule when you add a top-level folder.

On Windows without `make`, run the commands inside the Makefile directly.
