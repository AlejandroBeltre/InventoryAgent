-- Grants for the two-role PostgreSQL setup (NFR-4, S2-12). Idempotent: run it as the OWNER
-- role after EVERY `migrate` (local compose, CI, Railway release step).
--
--   psql "$OWNER_DATABASE_URL" -v ON_ERROR_STOP=1 -v app_role=<app role name> \
--        -f .github/scripts/db-grants.sql
--
-- The app role name is passed by NAME. This file contains no credentials.
--
-- APPEND-ONLY TABLES: tables the app role may only SELECT and INSERT on. To protect a new
-- audit table (S2-17 adds the PlatformAuditEvent table), add its table name to the list
-- below, nothing else. Every other table gets full DML.
\set ON_ERROR_STOP on
\if :{?app_role}
\else
  \echo 'app_role is required: -v app_role=<name>'
  \quit 1
\endif

-- Edit this list (comma separated, no spaces). Tables that do not exist yet are skipped.
\set append_only_tables 'audit_auditevent'

-- 1. Nobody gets anything by default.
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO :"app_role";

-- 2. Full DML for the app role on every table, and use of every sequence.
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO :"app_role";
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO :"app_role";

-- 3. Append-only tables: take everything back, then grant SELECT and INSERT only
--    (plus USAGE on the table's own sequence, if it has one).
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
