# Security review: S2-14 test-only database reset (PR #16)

Branch `task/S2-14-test-db-reset` (commit e44bb48). Reviewer: security agent. Scope: `backend/tests/db_reset.py`, `backend/tests/conftest.py`, `backend/tests/test_db_reset.py`, `backend/audit/README.md`.

## Verdict: APPROVED, with one Medium finding (F1) that I ask the builder to fix before merge, and Low items.

Nothing here weakens production. No production file changed. The append-only triggers are never disabled, no TRUNCATE or DELETE is issued, and I could not leave the triggers disabled after a reset. F1 is a safety gap in the helper's own guard. I do not classify it as blocking because the fixture path cannot reach a non-test database, but it is a one-line-class fix and the builder should do it (the README states the guard as if it were airtight). If the builder declines, the human must accept F1 explicitly.

## What I ran (throwaway postgres:16-alpine on port 55462, removed afterwards; scratch worktree, no change to the repo)

- `tests/test_db_reset.py` on real Postgres 16: 18 passed.
- Marked a trigger disabled (`ALTER TABLE audit_auditevent DISABLE TRIGGER USER`) and set `session_replication_role = replica` inside a `transactional_audit_db` test. After teardown the next test saw triggers installed and enabled and the role back to `origin`. The reset recreates the table, and `conn.close()` ends the session state. Pass.
- Called `reset_test_database()` with the DB named `inventory`: refused (`ResetRefused`). Pass.
- Called `reset_test_database()` directly (no fixture) with `DATABASE_URL` pointing at a database named `test_real` holding a table `precious`: the helper dropped `precious` and migrated the schema over it. This is F1.

## Findings

### F1 (Medium): the guard checks the name prefix only, so any database named `test_*` is wipeable when the helper is called without the fixture
File: `backend/tests/db_reset.py:73-77` (`_assert_test_database`), called at `:117` and `:140`.
Evidence: reproduced above. With `DATABASE_URL=.../test_real`, a test that calls `reset_test_database()` directly inside `django_db_blocker.unblock()` and never requested `django_db_setup` operates on `test_real` itself. Through the fixture the target is safe, because `django_db_setup` runs first and Django renames the connection to `test_<name>` (so a real `test_real` becomes `test_test_real`). The direct path (the documented "inside a test, call `reset_test_database()` where you would have called `flush`") does not guarantee that setup ran in the same way, for example a future helper, a script, or a module-scope call.
Also relevant: `DJANGO_SETTINGS_MODULE` spoofing is trivial (`str.endswith("settings_test")` accepts `evil.settings_test`, line 70), and `settings_test` inherits `DATABASE_URL` from the environment. Nothing in CI points at a `test_*` DB (CI uses `.../inventory`), so exposure today is a developer or CI misconfiguration only.
Required fix: make the refusal require that the connection name is the one Django created for tests, not just a prefix. Record the created test DB name when `django_db_setup` completes (override or wrap it in `conftest.py`, or capture `connection.settings_dict["NAME"]` after setup together with the original name) and require equality, with the original name not starting with `test_` ... or simply require `name == "test_" + original_name` where the original comes from `settings.DATABASES[alias]` before setup (pytest-django xdist adds `_gwN`; allow that suffix). Also compare the full module name exactly: `settings.SETTINGS_MODULE == "config.settings_test"`. Add a test that a DB named `test_x` that was NOT created by `django_db_setup` is refused.

### F2 (Low): refusal and failure inside `finally` can mask the real test failure, and a refused reset leaves committed rows behind
File: `backend/tests/db_reset.py:150-155`. `_assert_test_database` runs before `unblock()` so no work happens on a refused target (good). But if `reset_test_database` raises `ResetRefused` in the `finally` (for example the test changed the connection), it replaces the test's own exception, and committed data from the test stays in the shared DB for later rolled-back tests. Required fix: on `ResetRefused` in teardown, call `pytest.exit` as for other failures (same reasoning as the code already applies to failed rebuilds), or chain the original exception.

### F3 (Low): verification ignores privilege problems by string match
File: `backend/tests/db_reset.py:100-112`. It filters out any problem containing `has UPDATE/DELETE/TRUNCATE` or `column-level`. That is acceptable because the test role is a superuser by design and the restricted-role privilege test (`_assert_restricted_role_still_cannot_write`, rolled back) proves privileges separately, and I confirmed it still bites after a reset on Postgres. However the filter is a substring match on messages from `audit/checks.py`; if those messages change, the filter silently stops filtering (fails loudly, safe direction) or filters something else. Required: none now; add a comment that the privilege assertions live in `test_db_reset.py`, or share a constant from `checks.py`.

### F4 (Low): drop-everything relies on role ownership and drops all `public` objects
File: `backend/tests/db_reset.py:30-62`. Builder-listed gap, confirmed. Drops only tables, views, sequences and non-extension functions. Custom types or domains in `public` would make `migrate` fail loudly (safe, and `pytest.exit` aborts). Acceptable.

### F5 (Low, infra): the production image contains the `tests` package
File: `backend/Dockerfile:16` (`COPY backend/ ./`). `tests.db_reset` is importable in the deployed image, so the static ban is the only barrier. Recommendation for `infra`: add `backend/tests` and `backend/**/test_*.py` to `.dockerignore` (open an infra task). Not caused by this PR.

## Review questions answered

1. Wiping a real DB: through the fixture, no. Refusal order is settings module, then name; both run before any drop, and again inside `reset_test_database`. The owner's local `inventory` DB is protected (name `inventory` refused; pytest-django would target `test_inventory`). xdist `gw` suffixes keep the `test_` prefix, so a worker only ever touches its own DB. Bypass: only F1 (direct call at a `test_*` DB), env var spoof of the settings module name, or a mock; mocks and monkeypatching are test-side and cannot be stopped.
2. Triggers or privileges left weakened: not reproducible. Verification (`assert_append_only_triggers_installed`) runs inside `reset_test_database` after migrate, which is called from the `finally` (exception path confirmed by `test_cleanup_runs_when_the_test_body_raises`). It checks trigger presence, `tgenabled`, and `session_replication_role`. Any failure leads to `pytest.exit`. Partial failure (migrate error) also leads to `pytest.exit`. The app-role privilege test remains meaningful because it creates its own role in a rolled-back transaction.
3. Production importing it: AST ban covers every `.py` outside `tests/` including `config/` and `conftest.py` at backend root. Evasions not caught: computed-string `importlib`/`__import__`, `sys.modules`, entry points. Scope is right; the tripwire is the best a static test can do, and it is backed by F5. Accept.
4. Fixture design: fixture requires `django_db_setup` and the blocker, rejects `db`, `transactional_db`, `django_db_reset_sequences` and the `django_db` marker (also catches `live_server` via the closure). The cross-tenant `world` fixture uses `db`, so it cannot be combined (usage error, not silent). xdist is safe (per-worker DB). Test order: the two canary tests depend on file order, but only fail loudly. No path I found runs the rest of the suite on a half-rebuilt schema, since a failed rebuild aborts the session.
5. Documentation: accurate except the statement that refusal requires "a test database" implies stronger protection than F1 allows; update after the F1 fix. The `conftest.py` notes are accurate.
6. Strategy: drop-public-objects-and-migrate is acceptable. Recreating the DB needs CREATEDB and no active connections (fragile in CI and with xdist); a template-DB clone is faster and the cleaner long-term option (clone a migrated template per transactional test, no migrate cost) but needs the same privileges. Recommendation: keep the current approach for MVP; revisit a template clone if more than a handful of transactional tests appear.

## Assignment
- Owning agent (`backend-dev`): F1 (fix before merge), F2, F3.
- Later task or `infra`: F5.
- Human-only: none. The human merges, since this PR sits next to a Security-critical area.

Re-review after F1 is fixed.
