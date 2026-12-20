# audit: append-only audit log

Writing events: see the contract in `audit/services.py` (`record_event`). Nothing
outside `audit/` may construct `AuditEvent` (enforced by a test).

## Three layers of append-only

1. Python: `AuditEvent.save()` on an existing row, `delete()`, and
   `QuerySet.update/delete/bulk_update/bulk_create/update_or_create` raise
   `AppendOnlyViolation` (also on `all_tenants()`).
2. Triggers (migration `0002_append_only_triggers`): BEFORE UPDATE/DELETE (and
   TRUNCATE on Postgres) raise, for every role including the owner. SQLite has the
   UPDATE/DELETE equivalents so local tests exercise them.
3. Privileges (NFR-4): the application role should hold only SELECT and INSERT on
   `audit_auditevent`. `tests/test_audit.py::test_restricted_role_cannot_update_or_delete`
   creates such a role, `SET ROLE`s to it, and proves UPDATE, DELETE and TRUNCATE all fail
   with SQLSTATE 42501. It runs on Postgres (CI) and is skipped, with a visible reason,
   only on SQLite. The test disables the triggers inside its own rolled-back transaction
   so the failure can only come from the privilege check.

## Production grants on Railway (options, not decisions)

Railway provisions one Postgres user that owns every table the migrations create.
An owner can always `GRANT`/`ALTER` itself back, so `REVOKE UPDATE, DELETE` from the
sole role is a speed bump, not a barrier. Options:

- A. Two roles: a migration-owner role (runs `migrate`, owns the tables) and a
  separate app role with `GRANT SELECT, INSERT ON audit_auditevent` and full DML on the
  other tables. Strongest, needs a second set of credentials and a one-off setup
  script run by the human; `migrate` and the web/worker services use different
  `DATABASE_URL`s.
- B. Single role plus the triggers (already shipped). Works with Railway as is;
  a compromised app can still `DROP TRIGGER` or `ALTER TABLE ... DISABLE TRIGGER`
  because it owns the table.
- C. B now, A before the first real customer.

Local: the Docker Postgres user is a superuser; NFR-4 is proven by the test, not by
the local role setup.

## Tamper-evident hash chain (later, not implemented)

Option: add `prev_hash` and `hash = SHA-256(prev_hash || canonical row)` per tenant,
computed in `record_event` under a per-tenant advisory lock, plus a verify command.
It detects tampering by a privileged actor that bypasses triggers, at the cost of
serialising writes per tenant and a backfill/verify job. Anchoring the latest hash
outside the database (a log, an email) is what makes it meaningful.
