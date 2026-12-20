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

---

# Re-review of commit 30ec5f1 (F1, F2, F3 fixes)

## Verdict: BLOCKED (F1 is only partly fixed; one new High-severity bypass of the new guard, N1)

Scratch worktree at 30ec5f1 and a throwaway postgres:16-alpine on port 55463, both removed afterwards.

## What now works
- Exact settings module comparison (`!= "config.settings_test"`): `evil.settings_test` is refused (reproduced).
- Direct `reset_test_database()` with no `django_db_setup` in the session: refused ("django_db_setup has not created a test database"). Reproduced against `DATABASE_URL=.../test_real`.
- Setup done, then the connection name swapped to `test_real` by a test: refused when the recorded name differs. (Name swap tests that ran after a real setup refuse correctly.)
- F2: `ResetRefused` at teardown now calls `pytest.exit` (diff reviewed). F3: comment added.
- Verification still runs inside `reset_test_database` after migrate on every call, including the `finally` path, and failures there still `pytest.exit`. Existing 18 tests pass.
- S2-17 second table: the reset drops every table in `public` and re-migrates, so `audit_platformauditevent` and its triggers are recreated by its migration. After PR #17 merges, `find_append_only_problems` covers both tables (`PROTECTED_TABLES`) and the post-reset check will fail loudly if either set of triggers is missing. Not testable on this branch (the table is not in it); re-confirm once #17 is merged by running `test_db_reset.py` on the merged tree.

## N1 (High): the recorded name is not proof that Django created a test database; a transactional-only run wipes a `test_*` database
File: `backend/tests/conftest.py` (`django_db_setup` override) and `backend/tests/db_reset.py` `register_created_test_database` (`_CREATED_TEST_DATABASES[alias] = connection.settings_dict["NAME"]`).
Cause: pytest-django 4.14 `django_db_setup` sets up only the database aliases that the collected tests declare (`_get_databases_for_setup(request.session.items)`). Tests that request only `transactional_audit_db` (no `django_db` marker, no `db`) declare none, so Django creates no test database and does NOT rename the connection. The override then records the real configured name as "created".
Reproduction (actual fixture, no direct call):
1. Postgres with a database `test_real` holding a table `precious`.
2. `DATABASE_URL=postgres://.../test_real pytest tests/test_db_reset.py::test_teardown_rebuilds_after_a_transactional_test_with_an_event`.
3. The test passes and `precious` is gone: the real `test_real` was dropped and migrated over. With `DATABASE_URL=.../inventory` the same selection errors with `ResetRefused` (safe, but shows the fixture then has no test database at all).
This is also the scenario the fix was meant to close (a `test_*` database Django did not create), so F1 is not closed. Exposure is a developer or CI misconfiguration (DATABASE_URL at a `test_*` database plus a run that selects only transactional tests, for example `-k` or a single file), but the damage is data loss and the guard claims to prevent it.
Required fix (any one, preferably both):
- Record the original configured name before setup (for example in a session fixture or `pytest_configure` reading `settings.DATABASES[alias]["NAME"]`), and in the override register only if the recorded name is `test_` + original (plus an xdist `_gwN` suffix, or the explicit `TEST["NAME"]`). If NAME is unchanged, raise instead of registering.
- Make `transactional_audit_db` guarantee setup happened: raise `pytest.UsageError` unless the alias is in the registry, and ensure `_get_databases_for_setup` sees the alias (for example a collection hook that adds `pytest.mark.django_db`-equivalent databases for tests using the fixture, without the marker check clashing).
- Add a regression test that runs a transactional-only pytest subprocess against a throwaway DB named `test_*` holding a sentinel table and asserts the sentinel survives or the run errors.

## N2 (Low): other bypasses considered
- Recorded value settable by a test or env var: only by editing `db_reset._CREATED_TEST_DATABASES` or `settings_dict` in test code; no environment variable influences it. Test-side tampering cannot be prevented. Accept.
- xdist: each worker has its own session, so each records its own `test_*_gwN` name. Fine once N1 is fixed.
- Settings module guard compares the live `settings.SETTINGS_MODULE`; `DJANGO_SETTINGS_MODULE=evil.settings_test` is now refused. Accept.
- DATABASE_URL pointing at a leftover `test_<name>` from an earlier session: with the setup working, Django would create `test_test_<name>` (or with `--reuse-db` reuse it), so the reset touches only that; the N1 case above is the exception.

## Assignment
- `backend-dev`: N1 (blocking), regression test.
- Human: none. Re-review after N1. F2, F3 closed. F4 accepted. F5 stays with `infra`.

---

# Third pass: commit 435e4f9 (N1 fix)

## Verdict: APPROVED

Scratch worktree at 435e4f9 and a throwaway postgres:16-alpine on port 55465, both removed afterwards.

## Verification
- N1 reproduction: `DATABASE_URL=.../test_real` (holding `precious` with one row), selection `tests/test_db_reset.py::test_teardown_rebuilds_after_a_transactional_test_with_an_event` only. Result: 1 passed, `precious` and its row survived. The `django_db_setup` override created a fresh `test_test_real` database for the run and tore it down afterwards (no leftover test database in the cluster).
- Same selection with `DATABASE_URL=.../inventory`: passes on a freshly created `test_inventory`, which is removed afterwards. Previously it errored. The full `tests/test_db_reset.py` passes (24 tests).
- Regression test is real, not vacuous: I mutated the guard (registration unconditional, and the own-setup branch disabled) and ran `test_transactional_only_selection_never_touches_a_configured_test_named_database`. It failed (the subprocess wiped `precious`, the test's check hit `UndefinedTable`). It runs against a real Postgres subprocess and skips on SQLite (CI covers Postgres).
- Logic reviewed: configured names are recorded at `pytest_sessionstart`; registration happens only if the connection NAME equals `test_<configured>` or `test_<configured>_...` (xdist), or on SQLite is a different in-memory name; unchanged name registers nothing; `transactional_audit_db` raises `UsageError` unless the alias is registered; the override runs `setup_databases` itself only when a collected test uses the fixture and Django created nothing, after the base fixture (so migration settings and the xdist suffix are already applied).

## Further bypasses considered
- `TEST["NAME"]` set to a real database name: not equal `test_<configured>`, so not registered and refused. (The code comment mentions an explicit TEST NAME as accepted; it is not, which is the safer behaviour. Doc nit only.)
- DATABASE_URL already named `test_<x>`: derived name is `test_test_<x>`, never the configured database. Accepted.
- xdist: each worker records its own configured name and derived `_gwN` name at its own session start. Safe.
- Two aliases: only `default` is set up and registered; others would be refused. Accepted.
- `pytest_sessionstart` lives in `tests/conftest.py`, which is loaded early when the run targets `tests/` (testpaths, a file or a node id). If someone runs with a path where that conftest is not an initial conftest, the names are not recorded and the helper raises `ResetRefused` (loud, safe).
- Same name registered by another test, or mutating `_CONFIGURED_NAMES`/`_CREATED_TEST_DATABASES` from a test: test-side tampering, cannot be prevented. Accepted.
- Inherent Django behaviour (not new): setup with `interactive=False` drops an existing database literally named `test_<configured>` before creating it. Do not name a real database `test_test_*`.
- pytest-django version assumption: the override relies on `setup_databases`/`teardown_databases` from `django.test.utils` and pytest-django 4.14 only setting up declared aliases. A future pytest-django that changes this fails safe (unregistered, `UsageError`).

## Status
F1, F2, F3 and N1 closed. F4 accepted. F5 (exclude `backend/tests` from the production image) remains an `infra` follow-up and does not block this PR. Re-confirm `test_db_reset.py` on the tree after PR #17 (platform audit table) merges. Human: normal merge; no human-only items.
