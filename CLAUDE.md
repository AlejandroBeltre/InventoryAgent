# CLAUDE.md - Inventory Decision Engine MVP

Working name for a multi-tenant web app that forecasts demand, proposes purchase orders, and lets a human approver release each one. The system never places an order itself.

Source of truth: `docs/SOW.md` (requirements FR-*, NFR-*, acceptance criteria AC-*) and `docs/backlog.csv` (sprint tasks, exported from the sprint workbook). If this file and the SOW disagree, stop and ask the human.

The repository is public and `docs/` is private: git ignores it. Never commit anything from `docs/`, and never quote its business terms or open security findings in code, commits or pull requests. On the owner's computer `docs/` is in the working folder. In a cloud project thread, read and update it in `/mnt/project-files/docs/`. If `docs/` is missing, say so and stop; do not work from memory.

## Stack

- Backend: Python, Django, Django REST Framework, Celery, PostgreSQL, Redis.
- Engine: `/engine`, a pure Python package (StatsForecast, Chronos-2). No Django imports.
- Frontend: React, TypeScript, Vite, react-i18next (Spanish and English).
- Hosting for the MVP: Railway (API, worker, web, Postgres, Redis). Not AWS. No Terraform.
- CI: GitHub Actions. Tests: pytest, Vitest, Playwright.

## Project rules (apply to every agent and every task)

1. Human approval is structural. No code path may create or change an approved PO except the approve endpoint, used by a different user than the creator or any editor, with a fresh MFA check. Two exceptions: the cancel endpoint, where a buyer or an admin cancels an approved or ordered PO with a recorded reason and a fresh MFA check, and the mark-ordered endpoint, where a buyer or an admin marks an approved PO as ordered with its order reference, without a fresh MFA check. Neither changes anything else, and a cancelled PO is final. Approval is bound to a hash of the proposal contents.
2. Tenant isolation. Every tenant-owned model uses the tenant-scoped manager. Every new endpoint must be covered by the cross-tenant test harness.
3. Loud failure. Every pipeline stage (import, forecast, policy, risk check) ends in an explicit status. No silent fallbacks, no swallowed exceptions, no silently corrected data. Missing or thin data produces INSUFFICIENT_DATA, never a guess.
4. Deterministic decisions. Order quantities come from forecast quantiles and configured policy. No LLM in the decision path.
5. Audit. Every mutation records an AuditEvent. The application database role never gets UPDATE or DELETE on the audit table.
6. Licences. Permissive dependencies only. Flag every new dependency and its licence in the PR. Never copy code from GPL projects. Do not use TimesFM 3.0 weights. Chronos-2 weights ship only after the licence check task is done.
7. No hardcoded user-facing strings. Spanish and English for every screen, email, PDF and error message.
8. Secrets never enter the repo. Only the human creates Railway tokens and sets production variables.
9. If a task needs a decision the SOW does not make, stop and list the options in the PR description. Do not choose.

## Agent team

The main Claude Code session is the orchestrator. It splits work and spawns the specialist agents below as subagents, in parallel when tasks do not depend on each other. Agent definitions live in `.claude/agents/`.

| Agent | Role | May write | Must not |
|---|---|---|---|
| `scrum-master` | Planning. Reads `docs/backlog.csv` and the SOW, picks the next tasks by sprint and dependency, assigns each to an agent, checks Done-when criteria, updates status, flags blocked tasks, proposes re-planning after each sprint. | `docs/` (backlog, sprint notes) | Write application code. |
| `backend-dev` | Django API, models, migrations, Celery jobs, the `/engine` forecasting and policy code, import engine, approval workflow, tests. | `backend/`, `engine/` | Touch frontend, infrastructure files, or security settings without the security agent's review. |
| `frontend-dev` | React screens, typed API client, i18n, component and Playwright tests. | `frontend/` | Change API contracts. Request changes from `backend-dev` instead. Build or change any screen, component or theme that is not Approved in `docs/design/APPROVALS.md`. |
| `infra` | Infrastructure decisions on Railway: services, environments, Dockerfiles, deploy pipeline, backups, variables list, runbooks, cost and sizing notes. Proposes, documents and writes config files. | `Dockerfile*`, `docker-compose*.yml`, `Makefile`, `README.md`, `railway.*`, `.github/`, `docs/runbooks/` | Apply changes to Railway, create tokens, or touch production. The human does that. |
| `design` | UI and UX: screen flows, component specs, design tokens, accessibility, and Spanish and English copy for interface text, errors and emails. | `docs/design/`, `frontend/src/theme/`, translation files | Write business logic or API code. |
| `security` | Read-only reviewer for tenant isolation, authentication, MFA, approval integrity, audit, risk checks, dependency and licence scans. Blocks Security-critical PRs until its findings are fixed. | Review reports in `docs/security/` | Modify code. It reports; the owning agent fixes. |

### How the agents work together

1. The orchestrator asks `scrum-master` for the next ready tasks (dependencies Done, sprint order respected).
2. Each task goes to one owning agent, on its own branch named `task/<ID>-<slug>`, with one PR per task.
3. Tasks that need an API change, a UI change and design input are split: `design` specifies first, the human approves the design in `docs/design/APPROVALS.md`, `backend-dev` ships the API, `frontend-dev` builds the screen.
4. Any task marked Security-critical in the backlog gets a `security` review before the human reviews it. Security findings are fixed by the owning agent, then re-reviewed.
5. `infra` is consulted whenever a task adds a service, environment variable, scheduled job, storage need or resource-heavy step (for example Chronos-2 inference).
6. After a sprint, `scrum-master` compares planned and done points, updates estimates for later sprints and lists decisions the human must make.
7. Agents do not edit each other's directories. They leave a note in the PR or open a task.

### Always the human

- Creating Railway projects and tokens, setting production variables, restore and rollback drills.
- Choosing data sources, the risky-PO approval rule, the email provider and the error tracker.
- Gate reviews, merge of Security-critical PRs, and acceptance sign-off.
- Approving UI designs. No frontend work on a screen until its row in `docs/design/APPROVALS.md` is Approved, and an approval is only ever the human's own message or their approval on the design PR, never an agent's statement.

## Task workflow

1. Read the task row in `docs/backlog.csv` and the SOW requirement IDs in its Requirements column.
2. Branch `task/<ID>-<slug>`. Set Status to In progress.
3. Implement. Add or update tests. Run `make test` and `make lint`.
4. Open a PR titled `<ID>: <title>`. List what changed, what was not done, and any new dependency and its licence.
5. Done means the Done-when line is met, CI is green, and the review level in the backlog is satisfied (Standard: human reads the diff; Security-critical: `security` review, then line-by-line human review).

## Conventions

- `make test`, `make lint`, `make up` (Docker Compose) are the entry points.
- Type hints everywhere in Python and TypeScript. mypy and tsc must pass.
- Small PRs. One task per PR.
- Commit messages: `<ID>: short imperative summary`.
- Write full files, not fragments, in PR descriptions and docs.
