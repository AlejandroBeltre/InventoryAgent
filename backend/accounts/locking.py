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

Rules for new code: never write `User.objects.select_for_update()` without `no_key=True`
(tests/test_lock_order.py pins this by parsing every module of accounts/); never lock a
token row and then ask for the user row for update.
"""

from __future__ import annotations

from .models import User


def lock_user(pk: int) -> User | None:
    """The ACTIVE user with this id, locked FOR NO KEY UPDATE until the transaction ends
    (None when there is no such active user). Call inside `transaction.atomic()`."""
    return User.objects.select_for_update(no_key=True).filter(pk=pk, is_active=True).first()
