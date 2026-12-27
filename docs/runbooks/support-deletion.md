# Runbook: remove or restore a client record (S2-22)

Human only (support operator). Users never delete records: they edit them, add a stock adjustment, or
deactivate an item, supplier or supplier part. A client who really needs a record removed asks support,
and support follows this page. The record is marked deleted and hidden everywhere in the product. It
stays in the database, and it can be restored.

This is not an erasure. The row and the audit event keep all the values. A legal request to erase
personal data is a different procedure, which does not exist yet: take it to the owner.

## Before you run anything

1. Open a ticket with the client's request in writing. It needs what to remove and why.
2. Confirm that the request comes from an active administrator of that organisation, through a contact
   you already had. Do not rely on the address or phone number in the request itself.
3. Ask whether an edit, a stock adjustment or a deactivation solves it. Prefer those: removing a sale or
   a count changes the demand forecasts.
4. Get the id of each record. The API returns it as `id` in every list and record.

## Remove

Open a shell on the api service and do a dry run first. It runs every check and writes nothing:

    python manage.py support_record delete --tenant <slug> --kind sale --id 120 --id 121 \
        --reason "Duplicate of sale 119, loaded twice by mistake" --ticket SUP-42 --operator "Your name"

Kinds: `item`, `supplier`, `supplierpart`, `sale`, `purchase`, `stockrecord`, `stockadjustment`,
`stockoutperiod`. At most 100 ids per run, all of one kind. Either all are removed or none.

Compare the tenant and every value it prints with the ticket. Then run the same command with `--apply`,
and copy the audit correlation id it prints into the ticket.

The reason, ticket and operator name stay in the client's audit log for good, and the client can export
it. Write the reason for the client to read. No passwords, and no personal details that are not needed.

The operator name is what you type, not a login: the system has no support accounts yet. Never run it
under someone else's name.

## Restore

    python manage.py support_record list-deleted --tenant <slug> --kind sale
    python manage.py support_record restore --tenant <slug> --kind sale --id 120 \
        --reason "..." --ticket SUP-43 --operator "Your name"

Add `--apply` after checking. The record comes back exactly as it was. `list-deleted` shows the last 200.

## When it refuses

Nothing was written. The code is in the message.

| Code | What to do |
|---|---|
| `in_use` | Live records point at it. Deactivate it instead, or remove those records first if the client asked for that too. |
| `conflict` | On a restore, a live record now has the same SKU, name, or item and date. Ask the client which one is right. |
| `parent_deleted` | Restore the item, supplier or supplier part it names first. |
| `not_found` | The id is wrong or belongs to another organisation. Check the tenant slug. |
| `already_deleted`, `not_deleted` | Someone has done it already. Check the ticket and the audit log. |
| `invalid_reason`, `invalid_ticket`, `invalid_operator` | Fill it in. The reason needs 10 to 500 characters. |

A database deadlock error also means nothing was written: run the command again.

## Limits to know

- The app's database role cannot delete the rows of these records (S2-37, `audit-database-roles.md`).
  It can still update them, so never change one with raw SQL: that would leave no audit event.
- A deleted SKU, supplier name or count date is free again: the client can create a new record with it.
- **Do not redeploy an image older than S2-22 while deleted records exist.** The old code does not know
  the marker, so every deleted record becomes visible and editable again. Fix forward instead. If an old
  image must run, tell the owner first, and run `list-deleted` for each tenant and kind to know what will
  reappear.
- Rolling back the database migrations refuses while deleted records exist, for the same reason. Later
  migrations may already be reversed when it refuses. Run `python manage.py migrate` to return to the
  latest state before anything else.
