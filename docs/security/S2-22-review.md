# S2-22 security review: soft delete and support-only deletion

Branch `claude/project-thread-p3vdu0` (head 013d166, diff `origin/main...HEAD`). Reviewer: security agent.
Scope: 23 files. `tenants/soft_delete.py`, the `support` app and its command, migrations `catalog 0006` and `history 0003` with `_soft_delete.py`, the model, check, view and lock-order changes, the tests and `docs/runbooks/support-deletion.md`. Callers read: catalog and history views, serializers and services, `audit/services.py`, `accounts/errors.py`. No new dependency, endpoint, serializer field or translation.

## Verdict: APPROVED (not blocked), on condition that CI is green on Postgres 16

No request path can see, count, change, revive or infer a deleted row. Every deletion and restore is audited in the same transaction, and no race leaves a live record pointing at a deleted one. There are six Low findings. Finding 1 is a wrong error (500 instead of 400) in a rare race; it stores and leaks nothing. Finding 2 must be fixed before the import engine (S2-05).

**This review is by reading only. I ran no tests, migrations or probes.** Statements about PostgreSQL locks and finding 1 are reasoned from the code. The runs I ask for are listed below.

## Answers to the questions

### Can a request path reach a deleted row? No.

| Route | Why not |
|---|---|
| List, detail, count, search, ordering, filters | Every view starts from `Model.objects`, which filters `deleted_at IS NULL` (`soft_delete.py:109-111`). `?item=<deleted id>` gives the same empty list as an unknown id |
| `select_related`, `item__sku`, `supplier__name` | These joins go from child to parent. A live child never has a deleted parent (usage check plus trigger), so the joined row is live |
| Reverse joins and aggregates | These do see deleted rows, as the module says. No production code has one today (finding 3) |
| Foreign keys in a body | `TenantRelatedField` uses the live manager. The answer is the same as for an unknown id; tested |
| Uniqueness | All five constraints count live rows only. The serializers' own checks and `validate_constraints` use the live manager |
| Change or revive through PATCH | `get_object(for_update=True)` waits for the deletion, then finds no row: 404. A stale `save()` updates nothing, and its insert hits the primary key |
| Setting `deleted_at` in a body | No serializer has the field, and unknown fields are refused |

The client's audit log does show the deletion and the old values. That is the policy.

### Can anything else mark or hard delete? Not in current code.

`update`, `bulk_update`, `bulk_create`, `save`, `delete` and `_raw_delete` refuse on the live, unscoped and with-deleted querysets, as listed in the module. No code outside `support/` calls these on client records, uses `with_deleted()`, or imports `support`. `call_command` is already banned outside commands, so a view cannot run the command by name. Private Django calls (`save_base`, `_update`, a plain `QuerySet`) and raw SQL still bypass the Python guards. Raw cursors are banned by an existing test. One public call can change a deleted row's values (finding 2).

### Tenant isolation of `with_deleted()`: correct.

It needs a tenant context, filters on it, and refuses related managers. Support finds the tenant by slug only. An id of another tenant gives `not_found` and stops the whole run; tested.

### Audit: always written, and honest.

- `_mark` and `_record` run in one `transaction.atomic()` in both functions. `record_event` raises on any problem and nothing catches it. A dry run rolls back both.
- There is one event per record, with the values read under the lock, the reason, the ticket and a shared correlation id.
- `actor` is null and the name is stored as `declared_operator`, so the event does not claim a login that did not happen. See finding 6 for how it must be displayed.

### Locks and races

| Race | Deletion or restore first | Other side first |
|---|---|---|
| Sale, count, adjustment or period against deletion of its item | The insert waits on the trigger's `FOR KEY SHARE`, sees the marker and is refused | The deletion waits, then its usage check (a new statement, READ COMMITTED) sees the child: `in_use` |
| Purchase or new part against deletion of a parent | Nothing is stored, but the answer is a 500 (finding 1) | Same as above |
| PATCH of a record against its deletion | 404 | The deletion waits and records the new values |
| Restore of a child against deletion of its parent | If the parent goes first, the trigger refuses the restore: `conflict` | The parent's deletion waits, then is refused: `in_use` |
| Restore against a new record with the same unique values | The unique index refuses the new record | The unique index refuses the restore: `conflict` |

- **Missed parent:** none. `history_purchase` checks part, item and supplier; `catalog_supplierpart` checks item and supplier; the other four check item. A Postgres test fails if a future model points at a client record without the trigger. `_refuse_if_used` finds every foreign key itself.
- **Deadlocks:** I found no cycle for single-record API writes. Support holds rows of one model and only reads children, and a restore takes parents in the order part, item, supplier. A bulk insert touching several parents can deadlock with a multi-id run; PostgreSQL aborts one side and nothing is half written. S2-05 must treat that as an explicit failure or a retry.

### Migrations: safe in both directions, with one gap in the runbook.

Forwards adds nullable columns and rebuilds five unique constraints as partial ones. Old code can keep inserting during a deploy. Backwards locks the tables, checks for deleted rows before dropping anything, and refuses if there are any. Rolling back the code without the migrations is the gap (finding 4).

### Tests: strong on behaviour, thin on races.

All eight kinds are tested through the API, and the refusals, evidence rules, trigger coverage and reverse migration are good. The only race test is a sale against its item. `test_a_failed_audit_write_undoes_the_deletion` (:406) wraps the call in its own `transaction.atomic()`, so the test's rollback would hide a missing one in the service (finding 5).

## Findings

### 1 (Low): a purchase or new part that races a deletion gets a 500, not a 400

`backend/history/services.py:101-135`, `backend/catalog/services.py:46-49`, `backend/catalog/views.py:124-141`.

Both reference checks lock the parent. If support is deleting it, they wait and then get `None`, which they treat as "no problem". `save()` then raises `TenantMismatch` from `_validate_foreign_keys`. `_save` catches only `IntegrityError`, so the client gets a 500. The same can happen to any history write if the deletion commits just before `save()`. The trigger is never reached, so the statement in `_soft_delete.py:8` that the API answers with its normal 400 is wrong for this case. Nothing is stored and nothing leaks.

Required fix (`backend-dev`): in both checks, report a missing row as "does not exist" on its field. In `_save`, handle `TenantMismatch` like `IntegrityError`: validate again on a fresh serializer, and re-raise if that passes. Add the race tests from finding 5.

### 2 (Low, before S2-05): an upsert can rewrite a deleted row without an audit event

`backend/tenants/soft_delete.py:69-91`.

`bulk_create(update_conflicts=True, unique_fields=["id"], update_fields=["quantity"])` with the id of a deleted row becomes `ON CONFLICT (id) DO UPDATE`. That does not go through the live filter, so it changes the kept record. Only `deleted_at` itself is guarded. The conflicting row could also belong to another tenant, because only the new object's tenant is checked; that part existed before this PR. No code uses this today, but `history/services.py` names `bulk_create` as the path for imports.

Required fix (`backend-dev`): refuse `update_conflicts=True` on soft-deletable models, with a test. Open a task to do the same in `TenantQuerySet`.

### 3 (Low, follow-up): the reverse-join limit is only a comment

`backend/tenants/soft_delete.py:16-19`, `backend/tests/test_soft_delete.py:276-301`.

`Count("sales")` or `filter(sales__date=...)` on an item counts deleted sales, and nothing would catch it. The source scan also misses the names inside strings and longer lookups, such as `getattr(m, "with_deleted")` or `deleted_at__isnull=`.

Required fix (`backend-dev`): add a source test that refuses reverse lookups and aggregates over the relations of `RECORD_MODELS`, and extend the scan to strings and lookups. Do this before the first endpoint, import or forecast query that aggregates history.

### 4 (Low): rolling back the code shows deleted records again

`docs/runbooks/support-deletion.md`, "Limits to know"; also `docs/runbooks/audit-database-roles.md:86-87`.

The runbook covers only rolling back migrations. An older image that runs against the new schema has no live filter, so every deleted record becomes visible, countable and editable. The existing rollback advice is "Redeploy the previous image". Also, a refused migration rollback can stop half way: history is reversed and committed before catalog refuses, and the app then does not work until `migrate` runs forward again.

Required fix (`backend-dev` or `infra`): add both points to the runbook. Once a record has been deleted, never redeploy an image older than S2-22.

### 5 (Low): test gaps

`backend/tests/test_soft_delete.py:406-419, 497-553`, `backend/tests/test_membership_ban.py:109-111`.

- No race test for a purchase, a supplier part, or a restore against the deletion of its parent.
- The failed-audit test proves its own transaction, not the service's.
- `support/services.py` is exempt from the whole account-model ban. The comment says it is pinned by `test_soft_delete.py`, but only `RECORD_MODELS` is pinned. An import of account models there would not be noticed.

Required fix (`backend-dev`): add the three races on Postgres, through the API for the first two (expect 400). Remove the outer `transaction.atomic()` in the failed-audit test. Add a test that `support/services.py` imports nothing from `accounts`.

### 6 (Low): two statements about the design are inaccurate or incomplete

- `backend/accounts/locking.py:45` says support is the one place that takes plain `FOR UPDATE` on catalog and history rows. `catalog/views.py:114` does it for every PATCH and PUT. I found no deadlock from this, but the file is the reference for lock order. Required fix (`backend-dev`): correct the text.
- `AuditEvent.actor` is documented as "Null for system actions". A support deletion also has no actor. Required fix (S6-03, audit screen and CSV export): show `declared_operator`, marked as not verified, and never show these events as "System".

### 7 (Info): the database itself does not refuse a hard delete

The app role has full DML on the client tables, so "never erased" is a Python rule. Revoking DELETE on the eight tables in `.github/scripts/db-grants.sql` would make it a database rule. Suggested to `infra` as a separate task. `list-deleted` and dry runs show client data without an audit event; the policy covers mutations only, so this is a note for the owner.

## Defaults left to the owner

I judge only whether each is safe until the owner decides. I do not choose.

| Default | Safe for now? | What the owner should know |
|---|---|---|
| A deleted SKU, name or count date is free again | Yes | An item can be deleted only after its history is, so the new item inherits nothing. A restore is refused while the new one exists. Two items with one SKU can appear in the audit log; the id tells them apart |
| Operator is declared, not authenticated | Yes, for the MVP | The name can be false. The real control is who can open a shell on the api service, so keep that list short and named. Alternative: support accounts with MFA |
| One operator is enough | Yes, for the MVP | Someone with that shell could already bypass a second approval in code. The client is not notified. Alternatives: a second person on the ticket, or an email to the client's administrators |
| The client can read the reason | Yes | It is the more honest choice. The text cannot be removed later, so the runbook's warning about personal details matters |

## Runs I ask for

1. The full backend suite on Postgres 16, not SQLite: the trigger, race and reverse tests are skipped on SQLite. Also `makemigrations --check`, ruff and mypy.
2. A purchase and a supplier part created through the API while an open transaction is deleting the item, then commit. I expect a 500 now and a 400 after the fix.
3. A child restored while its parent is being deleted, in both orders. I expect `conflict` and `in_use`.
4. `bulk_create` with `update_conflicts` on the id of a deleted sale. I expect the row to change now and a refusal after the fix.
5. Mutations, each alone, each expected to fail a test: remove `atomic()` from `delete_records`; remove `_refuse_if_used`; remove `AND deleted_at IS NULL` from the trigger; remove the `OLD.deleted_at IS NOT NULL` branch (I expect this one to survive until the restore race test exists).

If run 1 fails, or run 3 leaves a live record with a deleted parent, this approval no longer holds.

## Actions

| Finding | Severity | Owner | When |
|---|---|---|---|
| 1 | Low | backend-dev | This PR preferred; otherwise before the first production deletion |
| 2 | Low | backend-dev | This PR preferred; at the latest before S2-05 merges |
| 3 | Low | backend-dev | Before the first query that aggregates history |
| 4 | Low | backend-dev or infra | This PR (documentation) |
| 5 | Low | backend-dev | With finding 1 |
| 6 | Low | backend-dev; S6-03 for the display | Lock text in this PR; display in S6-03 |
| 7 | Info | infra, owner | Separate task |

The PR is **not blocked**. As a Security-critical task it still needs the human's line-by-line review.

## Re-review (commit 72140e3)

Scope: `git show 72140e3`, plus the merge of `main` before it (d064d94, which brings S2-23 and S2-30). The sections above describe 013d166. Line numbers have moved, and the history migration is now `0004_soft_delete.py`.

**Final verdict: APPROVED (not blocked). Merge only with green CI on this commit.** Findings 1 to 5 are closed. The code part of finding 6 is closed, and its display part belongs to S6-03. I found no new problem that needs work in this PR; two Info notes are below.

I read the change and ran nothing. When I checked GitHub, the CI jobs for 72140e3 were still in progress.

| Finding | Status | Why |
|---|---|---|
| 1. 500 on a race | Closed | `CatalogViewSet._save` also catches `TenantMismatch`, after its savepoint has rolled back. It validates the input again and re-raises if that passes, so a real tenant error still surfaces as a 500. It covers every catalog and history write |
| 2. Upsert | Closed | `_NoUpsert` refuses `bulk_create` with `update_conflicts`, `update_fields` or `unique_fields` in both `TenantQuerySet` and `UnscopedTenantQuerySet`. The live, with-deleted, audit and membership querysets inherit from these or refuse earlier. The older cross-tenant gap is closed too, so it needs no separate task. No production code used upserts |
| 3. Reverse joins | Closed | The scan takes the relation names from the models, so a new relation is covered, and seven sample forms prove that it detects them. The `deleted_at` and `with_deleted` scan now reads string constants and longer lookups |
| 4. Rollback | Closed | The runbook forbids redeploying an image older than S2-22 while deleted records exist, and explains how to recover from a half-finished migration rollback |
| 5. Test gaps | Closed | The race test covers a new sale, a new purchase and a restored part, in both orders, and checks the refusal codes. The failed-audit test now relies on the service's own transaction. The account-model ban runs on `support/services.py`, and only four introspection uses are allowed |
| 6. Statements | Code part closed | `accounts/locking.py` now names both users of plain `FOR UPDATE`. Showing `declared_operator` as unverified stays open for S6-03 |
| 7. DELETE in the database | Open (Info) | Separate task for `infra` and the owner |

**Merge with S2-23 and S2-30.** `history 0004` depends on `0003_date_list_indexes` and `catalog 0006`, so each app has one latest migration. The new indexes do not affect uniqueness, the triggers or the reverse check. The member list reads no soft-deletable model.

### Results reported by the coordinator, not by me

| Run asked for | Reported result on PostgreSQL 16 |
|---|---|
| 1. Suite and checks | `test_soft_delete.py` and `test_lock_order.py`: 68 passed. ruff, mypy and `makemigrations --check` clean. The full suite is left to CI |
| 2. API race | A supplier part let `TenantMismatch` out of the view before the fix; 400 now |
| 3. Restored child, both orders | `conflict` and `in_use`, as expected |
| 4. Upsert | Refused |
| 5. Mutations | All four fail at least one test, and so does removing `TenantMismatch` from `_save`. The `OLD.deleted_at` mutation is caught by the new restore race, as intended |

### Notes (Info, no change needed to merge)

- The join scan is a tripwire, not a barrier. It misses a bare relation name in calls it does not list, such as `Q(sales=1)` or `get(sales=1)`. Reviews of queries that aggregate history should still check for this.
- `docs/runbooks/audit-database-roles.md:86-87` still says "Redeploy the previous image" without the new warning. `infra` should add a link to `support-deletion.md` the next time that file changes, and before the first deletion in production.

The PR still needs the human's line-by-line review, as a Security-critical task.
