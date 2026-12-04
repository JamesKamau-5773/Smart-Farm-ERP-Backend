# Frontend impact: a transaction's `date` is its farm day

For the ledger and customer pages. No frontend change is required.

## What changes

Every ledger transaction the API returns (`GET /api/finance/ledger`, the transaction in a payment's
response, customer and buyer transaction lists: all built by `_serialize_transaction` in
`app/api/finance.py`) keeps the same fields:

| Field       | Before                                                        | Now                                   |
|-------------|---------------------------------------------------------------|---------------------------------------|
| `date`      | The stored instant as ISO text, in the database session's offset | The farm day, `YYYY-MM-DD` (Africa/Nairobi) |
| `timestamp` | The stored instant as ISO text                                 | Unchanged                             |

Before, with production's database session in UTC, an entry made between 00:00 and 03:00 Nairobi
had a `date` such as `2026-12-03T22:30:00+00:00`, whose first 10 characters name the previous day.
Now it is `2026-12-04`, the day the backend files the entry under (the same day as its `bucket`).

## Where the web frontend reads it (`development`)

* Displayed with `formatDate(tx.date)`: `src/components/finance/ledger/TransactionSheet.jsx:67`,
  `src/components/finance/ledger/LedgerRow.jsx:38`, `src/pages/finance/CustomerProfile.jsx:36`,
  `:404`. `formatDate` reads `YYYY-MM-DD` as that local day (`src/lib/dateFormat.js:24-31`): same
  output.
* Grouped by day: `src/pages/finance/CustomerProfile.jsx:390` through
  `src/components/ui/GroupedDateRows.jsx:8`, which takes the first 10 characters. It now always
  groups under the farm day (before, under the UTC day for entries made between 00:00 and 03:00).
* Shown raw: `src/pages/external/CustomerPortal.jsx:108` would show `2026-12-04` instead of a full
  ISO time; the backend's `/statements/<token>` route currently returns 404, so nothing changes.
* Nothing sorts or compares `tx.date` expecting a time of day: `GroupedDateRows` sorts the day keys
  only (`:42`) and keeps the server's order within a day; the receipt's date and time come from
  the receipt's own `transaction_date` (`src/components/finance/ReceiptPreview.jsx:121`).

## If a time of day is needed

Use `timestamp` (the instant) and format it on the farm's clock; don't derive a day from it in the
frontend: `date` and `bucket` are the backend's answer.
