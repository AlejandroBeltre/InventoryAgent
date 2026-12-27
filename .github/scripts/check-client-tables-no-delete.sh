#!/usr/bin/env bash
# CI AND LOCAL DATABASES ONLY: it writes test data. S2-37.
#
# Proves, after db-grants.sql has run, that the APP role cannot DELETE or TRUNCATE any table with a
# deleted_at column, that the support deletion and restore still work as that role, that DELETE
# still works where the app needs it, and that the grants script refuses an unlisted table.
#
#   OWNER_URL=... APP_URL=... bash .github/scripts/check-client-tables-no-delete.sh
set -euo pipefail
: "${OWNER_URL:?}" "${APP_URL:?}"
cd "$(dirname "$0")/../.."
grants=.github/scripts/db-grants.sql
owner() { psql "$OWNER_URL" -v ON_ERROR_STOP=1 -Atqc "$1"; }
app() { psql "$APP_URL" -v ON_ERROR_STOP=1 -Atqc "$1"; }
fail() { echo "FAILED: $1"; exit 1; }

tables=$(owner "SELECT table_name FROM information_schema.columns
                 WHERE table_schema = 'public' AND column_name = 'deleted_at' ORDER BY 1")
[ "$(wc -w <<<"$tables")" -ge 8 ] || fail "expected at least 8 client tables, found: $tables"
for table in $tables; do
  for stmt in "DELETE FROM $table" "TRUNCATE $table CASCADE"; do
    if out=$(app "$stmt" 2>&1); then fail "the app role ran: $stmt"; fi
    grep -qw "permission denied for table $table" <<<"$out" || fail "$stmt: unexpected error: $out"
  done
  echo "ok: no DELETE or TRUNCATE on $table"
done

# DELETE is refused only where it should be.
app "DELETE FROM accounts_auththrottle" || fail "the app role lost DELETE on an ordinary table"

# The support procedure, end to end, as the app role.
slug="no-delete-$RANDOM$RANDOM"
manage() { (cd backend && DATABASE_URL="$APP_URL" python manage.py "$@"); }
marked() { app "SELECT (deleted_at IS NOT NULL) FROM catalog_item WHERE id = $id"; }
id=$(manage shell -v 0 -c "
from catalog.models import Item
from tenants.context import tenant_context
from tenants.models import Tenant
tenant = Tenant.objects.create(name='No delete', slug='$slug')
with tenant_context(tenant):
    print(Item.objects.create(sku='A', name='a', stock_unit='unit').pk)
")
why=(--tenant "$slug" --kind item --id "$id" --reason "CI proof of S2-37" --ticket CI
     --operator "CI job" --apply)
manage support_record delete "${why[@]}"
[ "$(marked)" = t ] || fail "the record is not marked deleted"
manage support_record restore "${why[@]}"
[ "$(marked)" = f ] || fail "the record is not restored"
[ "$(app "SELECT count(*) FROM audit_auditevent WHERE target_model = 'catalog.Item'
          AND target_id = '$id' AND event_type IN ('item.deleted', 'item.restored')")" = 2 ] \
  || fail "the deletion and the restore are not both audited"

# A new soft-deletable table that nobody listed stops the grants script.
role=$(app "SELECT current_user")
trap 'owner "DROP TABLE IF EXISTS zz_soft_delete_probe"' EXIT
owner "CREATE TABLE zz_soft_delete_probe (id int, deleted_at timestamptz)"
if out=$(psql "$OWNER_URL" -v ON_ERROR_STOP=1 -v app_role="$role" -f "$grants" 2>&1); then
  fail "the grants script accepted an unlisted table with deleted_at"
fi
grep -q "not in no_delete_tables: zz_soft_delete_probe" <<<"$out" || fail "unexpected error: $out"

# So does a role that could still delete, for example through a predefined role.
owner "DROP TABLE zz_soft_delete_probe"
owner "GRANT pg_write_all_data TO $role"
trap 'owner "REVOKE pg_write_all_data FROM $role"' EXIT
if out=$(psql "$OWNER_URL" -v ON_ERROR_STOP=1 -v app_role="$role" -f "$grants" 2>&1); then
  fail "the grants script accepted a role that can still delete client records"
fi
grep -q "can still DELETE or TRUNCATE" <<<"$out" || fail "unexpected error: $out"
echo "ok: soft delete works, client records cannot be erased"
