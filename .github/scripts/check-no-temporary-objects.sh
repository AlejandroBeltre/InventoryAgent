#!/usr/bin/env bash
# CI AND LOCAL DATABASES ONLY: it creates and drops a role. S5-15.
#
# Proves, after db-grants.sql has run, that the APP role cannot create temporary objects, and that
# the grants script takes the right away again and refuses a role that would keep it.
#
#   OWNER_URL=... APP_URL=... bash .github/scripts/check-no-temporary-objects.sh
set -euo pipefail
: "${OWNER_URL:?}" "${APP_URL:?}"
cd "$(dirname "$0")/../.."
owner() { psql "$OWNER_URL" -v ON_ERROR_STOP=1 -Atqc "$1"; }
app() { psql "$APP_URL" -v ON_ERROR_STOP=1 -Atqc "$1"; }
fail() { echo "FAILED: $1"; exit 1; }
role=$(app "SELECT current_user")
database=$(app "SELECT current_database()")
grants() {
  psql "$OWNER_URL" -v ON_ERROR_STOP=1 -v app_role="$role" -f .github/scripts/db-grants.sql 2>&1
}
refused() {
  if out=$(app "CREATE TEMPORARY TABLE zz_probe (id int)" 2>&1); then
    fail "the app role created a temporary table"
  fi
  grep -q "permission denied to create temporary tables" <<<"$out" || fail "unexpected error: $out"
}
refused

# A right that was given back, to everybody or to the role itself, is taken away by the next run.
owner "GRANT TEMPORARY ON DATABASE \"$database\" TO PUBLIC, \"$role\""
app "CREATE TEMPORARY TABLE zz_probe (id int)" || fail "the probe itself does not work"
out=$(grants) || fail "the grants script failed: $out"
refused

# A right that the role inherits stops the script.
cleanup() {
  owner "REVOKE TEMPORARY ON DATABASE \"$database\" FROM zz_temporary_probe"
  owner "DROP ROLE zz_temporary_probe"
}
owner "CREATE ROLE zz_temporary_probe"
trap cleanup EXIT
owner "GRANT TEMPORARY ON DATABASE \"$database\" TO zz_temporary_probe"
owner "GRANT zz_temporary_probe TO \"$role\""
if out=$(grants); then fail "the grants script accepted a role that keeps the right"; fi
grep -q "still has TEMPORARY" <<<"$out" || fail "unexpected error: $out"
echo "ok: the app role cannot create temporary objects"
