# CI and branch protection

Workflows live in `.github/workflows/`. Both run on every pull request and on pushes to `main`.

| Workflow | Job (status check name) | Steps |
|---|---|---|
| `backend.yml` | `backend (ruff, mypy, pytest)` | ruff check, ruff format check, mypy, pytest against a PostgreSQL 16 service |
| `backend.yml` | `engine (mypy, pytest)` | mypy and pytest on the pure Python engine package |
| `frontend.yml` | `frontend (lint, tsc, vitest, build)` | eslint, tsc, vitest, production build |

Dependencies are cached through `setup-python` (pip) and `setup-node` (npm).

## Branch protection settings for `main` (the human sets these on GitHub)

Settings > Branches > Add branch protection rule (or a ruleset) for `main`:

1. Require a pull request before merging. Require at least 1 approval.
2. Require status checks to pass before merging, and require branches to be up to date. Add these three checks:
   - `backend (ruff, mypy, pytest)`
   - `engine (mypy, pytest)`
   - `frontend (lint, tsc, vitest, build)`
3. Require conversation resolution before merging.
4. Do not allow bypassing the above settings (include administrators).
5. Block force pushes and branch deletion.
6. For Security-critical tasks, also require review from the code owner once a CODEOWNERS file exists.

A check only appears in the picker after it has run once, so open a first PR before configuring step 2.

The workflows hold no secrets. Do not add Railway tokens here until the deploy pipeline task.
