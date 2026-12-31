-- DEV AND CI REFERENCE. Never run against Railway without reading
-- docs/runbooks/audit-database-roles.md first: the human applies it there, as the OWNER role.
--
-- Grants for the two-role PostgreSQL setup (NFR-4, S2-12). Idempotent: run it as the OWNER
-- role after EVERY `migrate` (local compose, CI, Railway one-shot migrate service).
-- Requires PostgreSQL 15 or newer.
--
--   psql "$OWNER_DATABASE_URL" -v ON_ERROR_STOP=1 -v app_role=<app role name> \
--        -f .github/scripts/db-grants.sql
--
-- The app role name is passed by NAME. This file contains no credentials.
--
-- APPEND-ONLY TABLES: tables the app role may only SELECT and INSERT on. To protect a new
-- audit table (S2-17 adds the PlatformAuditEvent table), add its table name to the list
-- below, nothing else.
--
-- NO-DELETE TABLES (S2-37): the client records that only support may mark deleted (S2-22). The
-- app role keeps SELECT, INSERT and UPDATE, so the soft delete works, but it cannot erase a row.
-- A new model based on SoftDeletableModel needs its table in that list. The proposals with their
-- lines, edits, approvals, rejections, cancellations, placements, PDFs and risk checks (S5-02,
-- S5-05, S5-08, S5-14) are in it too: they are the record of what was proposed and approved,
-- and triggers refuse the changes that are not allowed.
--
-- Every other table gets full DML.
--
-- TEMPORARY OBJECTS (S5-15): only the owner may create them in this database.
--
-- FAIL CLOSED: the script aborts (non-zero exit) if a table in schema public is not in its list:
-- any table whose name contains 'audit', and any table with a `deleted_at` column. So a new
-- audit or client table can never silently get full DML.
-- The whole script runs in ONE transaction: on any error nothing is applied.
\set ON_ERROR_STOP on
\if :{?app_role}
\else
  \echo 'app_role is required: -v app_role=<name>'
  \quit 1
\endif

-- Edit these lists (comma separated, no spaces). Tables that do not exist yet are skipped.
\set append_only_tables 'audit_auditevent,audit_platformauditevent'
\set no_delete_tables 'catalog_item,catalog_supplier,catalog_supplierpart,history_sale,history_purchase,history_stockrecord,history_stockadjustment,history_stockoutperiod,forecasts_forecast,forecasts_backtest,proposals_itemplan,proposals_proposalrun,proposals_proposal,proposals_proposalline,proposals_proposaledit,proposals_approval,proposals_rejection,proposals_cancellation,proposals_placement,proposals_orderdocument,proposals_riskcheck'

BEGIN;

-- 0. Fail closed on unlisted audit and soft-deletable tables.
SELECT set_config('grants.append_only', :'append_only_tables', true);
SELECT set_config('grants.no_delete', :'no_delete_tables', true);
DO $$
DECLARE
  unlisted text;
BEGIN
  SELECT string_agg(c.relname, ', ') INTO unlisted
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
   WHERE n.nspname = 'public'
     AND c.relkind IN ('r', 'p')
     AND c.relname ILIKE '%audit%'
     AND c.relname <> ALL (string_to_array(current_setting('grants.append_only'), ','));
  IF unlisted IS NOT NULL THEN
    RAISE EXCEPTION 'audit table(s) not in append_only_tables: %. Add them to the list in db-grants.sql.', unlisted;
  END IF;

  SELECT string_agg(c.relname, ', ') INTO unlisted
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    JOIN pg_attribute a ON a.attrelid = c.oid
   WHERE n.nspname = 'public'
     AND c.relkind IN ('r', 'p')
     AND a.attname = 'deleted_at'
     AND NOT a.attisdropped
     AND c.relname <> ALL (string_to_array(current_setting('grants.no_delete'), ','));
  IF unlisted IS NOT NULL THEN
    RAISE EXCEPTION 'table(s) with deleted_at not in no_delete_tables: %. Add them to the list in db-grants.sql.', unlisted;
  END IF;
END
$$;

-- 1. Nobody gets anything by default (PostgreSQL 15+ already denies CREATE on public).
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM :"app_role";
GRANT USAGE ON SCHEMA public TO :"app_role";
SELECT format('REVOKE TEMPORARY ON DATABASE %I FROM PUBLIC, %I', current_database(), :'app_role')
\gexec

-- 2. Full DML for the app role on every table, and use of every sequence.
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO :"app_role";
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO :"app_role";

-- 3. Append-only tables: take everything back, then grant SELECT and INSERT only
--    (plus USAGE on the table's own sequence, if it has one). Same transaction as step 2,
--    so the app role never holds DML on them in a committed state.
SELECT format('REVOKE ALL ON TABLE public.%I FROM %I', t, :'app_role')
  FROM unnest(string_to_array(:'append_only_tables', ',')) AS t
 WHERE to_regclass('public.' || t) IS NOT NULL
\gexec

SELECT format('GRANT SELECT, INSERT ON TABLE public.%I TO %I', t, :'app_role')
  FROM unnest(string_to_array(:'append_only_tables', ',')) AS t
 WHERE to_regclass('public.' || t) IS NOT NULL
\gexec

SELECT format('GRANT USAGE ON SEQUENCE %s TO %I', pg_get_serial_sequence('public.' || t, 'id'), :'app_role')
  FROM unnest(string_to_array(:'append_only_tables', ',')) AS t
 WHERE to_regclass('public.' || t) IS NOT NULL
   AND pg_get_serial_sequence('public.' || t, 'id') IS NOT NULL
\gexec

-- 4. No-delete tables: the app role keeps SELECT, INSERT and UPDATE. Same transaction as step 2.
SELECT format('REVOKE DELETE, TRUNCATE ON TABLE public.%I FROM %I', t, :'app_role')
  FROM unnest(string_to_array(:'no_delete_tables', ',')) AS t
 WHERE to_regclass('public.' || t) IS NOT NULL
\gexec

-- 5. Verify the effect, inherited rights included. An error here rolls everything back.
SELECT set_config('grants.app_role', :'app_role', true);
DO $$
DECLARE
  open_tables text;
BEGIN
  SELECT string_agg(t, ', ') INTO open_tables
    FROM unnest(string_to_array(current_setting('grants.no_delete'), ',')) AS t
   -- a table that does not exist yet gives NULL and is skipped
   WHERE has_table_privilege(
           current_setting('grants.app_role'), to_regclass('public.' || t), 'DELETE, TRUNCATE');
  IF open_tables IS NOT NULL THEN
    RAISE EXCEPTION 'role % can still DELETE or TRUNCATE: %. Remove its inherited rights.',
      current_setting('grants.app_role'), open_tables;
  END IF;
  -- Also when the REVOKE above only warned, because the script did not run as the database owner.
  IF has_database_privilege(current_setting('grants.app_role'), current_database(), 'TEMPORARY') THEN
    RAISE EXCEPTION 'role % still has TEMPORARY on database %. Run this as the database owner and remove its inherited rights.',
      current_setting('grants.app_role'), current_database();
  END IF;
END
$$;

COMMIT;
