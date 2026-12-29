"""Lock order for the authentication code (S2-20, S2-02 security finding F12).

THE ORDER, everywhere in accounts/:

    1. the user row, locked with FOR NO KEY UPDATE (`lock_user`),
    2. then rows of the user's tokens (`RefreshTokenRecord`), ordered as the code needs
       (a family, or all of the user's rows),
    3. then any other row (credential, recovery codes, audit insert).

Why FOR NO KEY UPDATE and not FOR UPDATE: inserting a row that has a foreign key to the user
(a new refresh token record, which `rotate_refresh` does AFTER it has locked the family's
token rows) takes FOR KEY SHARE on the user row. FOR UPDATE conflicts with FOR KEY SHARE, so
an MFA or password writer holding the user row and then waiting for token rows deadlocked
against a refresh holding token rows and waiting for the user row. FOR NO KEY UPDATE still
serialises every writer that takes the same lock (that is what the callers need) but does
not conflict with FOR KEY SHARE, so the refresh insert never waits for the user lock, and
the cycle cannot form. The refresh path never takes the user row for update: it only reads
it and inserts a child row.

A plain UPDATE of a non-key column of the user (password, `token_valid_after`, `last_login`)
takes the same FOR NO KEY UPDATE lock implicitly, so password change, logout-everywhere and
login already follow this order without calling `lock_user`.

Rank 3 includes the MFA credential, recovery-code and challenge rows (`mfa.check_code` locks
the first two). The trap is an UPDATE of the user row (`last_login`, ...) made AFTER such rows
are locked: that takes the user lock late and cycles with `mfa.disable` and
`regenerate_recovery_codes`, which lock the user first and then delete those rows (S2-20 review
F1; `MfaVerifyView` therefore calls `lock_user` before `check_code`).

CATALOG ROWS (S2-21), a separate, later part of the order. The inactive-reference checks
(`history.services.check_purchase_references`, `catalog.services.check_part_parents_active`)
lock catalog rows in this ONE order everywhere:

    supplier part, then item, then supplier,

each FOR NO KEY UPDATE (`select_for_update(no_key=True, of=("self",))`), never plain FOR
UPDATE: a child insert (sale, stock record, adjustment, purchase, supplier part) takes FOR KEY
SHARE on its item and supplier, which FOR UPDATE would block, while FOR NO KEY UPDATE
still conflicts with the deactivation UPDATE (also FOR NO KEY UPDATE), which is the race the
checks close. A part update already holds its own part row (`get_object(for_update=True)`)
when it asks for item and supplier, a new part has no row to lock, and item or supplier
deactivation holds one row, so no cycle forms. These locks are taken after any user or token
lock (a catalog request holds neither).

Putting an item in a category (S4-06, `catalog.services.check_category_active`) locks the category
in the same way, after the item. Nothing locks an item or a supplier after a category.

A bulk load (S2-05, `catalog.services.lock_active_rows`) takes the same locks for whole sets, in the
same order: every supplier part, then every item, then every supplier, each set in pk order. It
updates its own import job row last, so cancelling a job never waits for catalog rows.

IMPORT LIMITS (S2-36): an upload and a commit request lock the tenant row, FOR NO KEY UPDATE, before
they count the tenant's import jobs, and then touch only their own job row. They hold no other lock
when they ask for it. The worker never locks the tenant row.

FORECAST RUNS (S3-07): a request to start a run locks the tenant row in the same way, before it
looks for a run in progress. The worker inserts the backtests of a batch and then its forecasts.
Both key-share their items in pk order, and a forecast then key-shares its new backtest (S4-01). It
updates its own run row last.

PROPOSALS (S4-07, `proposals.services.generate`) lock the tenant row in the same way, then the
proposed and approved proposals (S5-01, `proposals.states.lock_proposed`, in pk order), then the
supplier parts, the ordered items and the suppliers as a bulk load does, and only then insert.
`proposals.states.change_state` locks one proposal row, FOR NO KEY UPDATE, and then inserts its
audit event. A caller that needs a user, membership or tenant row locks it before the proposal.
`proposals.approvals.approve` (S5-02) locks the same row first. `proposals.decisions` (S5-03) locks
the membership of the person, then the tenant row (not to reject), then the proposal, and to
approve or to mark as ordered then its supplier parts, items and supplier in the usual order.
`proposals.documents.order_pdf` (S5-08) locks the proposal only.
To edit (S5-16), `proposals.decisions` locks the membership, the tenant and the proposal too, before
it calls `edit_proposal`.
`proposals.edits.edit_proposal` locks the tenant row and then the proposal, so that its risk checks
see every other edit (S5-06). An edit of the supplier then takes the supplier
parts, items and supplier in the usual order.
A write of a line takes FOR SHARE on its proposal in a trigger, so it waits for an approval.

SUPPORT DELETION (S2-22, `support.services`) takes plain FOR UPDATE on catalog and history rows,
of ONE model and in id order: it has to exclude the FOR KEY SHARE of a racing child insert. While
it holds them it only reads child rows, inserts audit events and, for a restore, lets the
live-parent trigger take FOR KEY SHARE on the parents in the order above. A writer that key-shares
several parents in another order (a bulk insert) can deadlock with it; PostgreSQL then aborts one
of the two, nothing is half written, and the operator runs the command again.
`CatalogViewSet.get_object(for_update=True)` also takes plain FOR UPDATE, on the single row an API
update edits.

MEMBERSHIP ROWS (S2-26) come BEFORE the user row: an administrator's MFA link or reset locks the
membership rows (`services._lock`, ordered by pk) to authorise the action, then `lock_user` on the
member. Never lock a membership row after a user row.

STEP-UP (S2-26 review F2): `MfaStepUpView` locks the credential (`check_code`) and then stamps a
token row, so it too calls `lock_user` first; without it, it deadlocks against `mfa.admin_reset`
(user, tokens, credential). Any code that locks both a credential and a token row does the same.

Rules for new code: never UPDATE the user row after taking credential, recovery-code, challenge
or token row locks without having called `lock_user` first (tests/test_lock_order.py flags it
within one function); never write `User.objects.select_for_update()` without `no_key=True`
(tests/test_lock_order.py pins this by parsing every module of accounts/); never lock a
token row and then ask for the user row for update.
"""

from __future__ import annotations

from .models import User


def lock_user(pk: int) -> User | None:
    """The ACTIVE user with this id, locked FOR NO KEY UPDATE until the transaction ends
    (None when there is no such active user). Call inside `transaction.atomic()`."""
    return User.objects.select_for_update(no_key=True).filter(pk=pk, is_active=True).first()
