# S2-34 security review: the organisation's currency

- Reviewed: commit `75f1d20` on local branch `s2-34-local` (parent `990e15e`), 2026-12-26.
- Checks run by the reviewer, in a copy outside the repository: the currency and tenant-hardening tests plus throwaway tests on SQLite, the migration drift check, 491 frontend tests, type check and lint. The full backend suite was not run, as requested; the coordinator is running it on PostgreSQL.

## Verdict: APPROVED

This verdict assumes the full backend suite passes. No finding blocks. Two points are informational.

## What was checked

| Question | Result |
|---|---|
| Tenant isolation | Holds. The API reads the currency from the caller's own active membership. The command updates one tenant by primary key, and an ambiguous slug or id is refused. Setting tenant A left tenant B without a currency and without an event |
| Audit in the same transaction | Holds. The update and `tenant.currency_changed` are in one `transaction.atomic()` block, in the tenant's context. Tested: when writing the event fails, the currency is rolled back. The event has the old and new value and no actor, like the other operator command |
| Two runs at once | Safe without a row lock. The update applies only if the tenant is active and still has the value that was checked; otherwise it is refused as `conflict` and nothing is written |
| Converted or guessed | Neither. No amount is read or written by the command. Without a currency the screens show the bare number. Amount fields send only the typed text; the sign and code are outside the input |
| Exact amounts | Formatting still works on decimal text, with up to 4 decimals for costs. Unlisted codes are refused by the command and by a database constraint |
| HTTP path that writes it | None. The only writer is the service, and only the command calls it. No serializer writes the tenant and there is no admin site. Tried: writes to `/api/auth/me/` give 405, and `currency_code` in an item is refused with 400 |
| Migration | Adds a nullable column and a constraint; existing tenants stay without a currency |
| Dependencies | None added |

The currency code is shown beside every sign, so "$" cannot be mistaken between DOP and USD.

## Informational

### I1. The first choice also labels amounts that already exist

`backend/accounts/services.py:513-523`. A change from one currency to another needs `--replace`. The first choice does not, even when the tenant already has costs and prices, and the command does not say so. Those amounts then appear in the chosen currency. This follows the one-currency decision, but a line in the command's output or in a runbook would help the operator check first. No runbook describes the command yet.

### I2. Open pages keep the old label for a while

`frontend/src/data/useCurrency.ts` reads the signed-in user's data. After `--replace`, an open page shows the earlier currency until that data is loaded again, at the latest when the access token is next refreshed by a request. Amounts are unaffected. Run the command when nobody is entering costs.

## Not verified

The owner's message quoted in `APPROVALS.md`: the reviewer has no access to that chat. The entry itself says that an agent read the message as the codes DOP, USD and EUR.
