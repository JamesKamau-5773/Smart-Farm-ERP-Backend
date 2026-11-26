# Backend backlog

Agreed work that is not scheduled yet. Each item says what it is, why, and what it needs.

## Buyer statement endpoint

`GET /api/finance/buyers/<id>/statement?from=YYYY-MM-DD&to=YYYY-MM-DD`, computed on the server:

- `buyer`: the buyer object, as the single-buyer route returns it.
- `lines`: each sale in the period (`date`, `shift`, `liters`, `rate`, `amount`, `amount_paid`,
  `payment_status`), from `SalesLedger`.
- `payments`: each payment in the period (`date`, `amount`, `method`, `reference_code`, receipt
  number), from `Transaction` and `PaymentAllocation`.
- `summary`: `liters_delivered`, `invoice_total`, `payments_received`, `opening_balance` and
  `outstanding_balance`.

Thin over existing data: no new tables. It supplies what the frontend's WhatsApp statement builder
(`src/lib/billing.js`) reads (`summary` and a per-day `consumption_breakdown`). Numbered invoices,
PDFs and tax are separate: they need decisions on numbering and tax rules first. The frontend has
never called the old invoice routes (`/buyers/<id>/invoice/generate`, `/invoices/<id>/send`).

## Phase 0B M-Pesa rebuild

Phase 0B M-Pesa rebuild (per-farm credentials, STK query verification, idempotent callbacks,
reconciliation); Phase 4 depends on it. Paused: it is a later feature, not part of the current
phases. Until then the callback stays unrouted (287f39c, Phase 0A).

## Cooperative member ownership

Cows have no owner/member column, so in a cooperative workspace every member FARMER can view and
change every member's cows (edit, milk, treatments, hold/release, delete). Needs a product
decision on how cooperatives use the app before any change. Production check C6
(`production-checklist.md`, Phase 1b) counts the cooperatives and their members.

## Services that still build HTTP responses

13 service modules still call `jsonify` / `error_response` (listed in
`tests/test_service_layer.py`, which only lets the list shrink): account_invitation,
account_provisioning, auth, breeding_accounting, cooperative, demo_session, medical, mpesa,
nutrition, page_access, password_reset, production, vet_visit. Convert a few at a time as breeding
and HR were: pin every response with tests against the old code first (coverage shows which paths
no test reaches), then return data / raise `ApiError` and let the route build the response.

## Known 500s in staff routes (unchanged so far)

Found while pinning the HR responses; kept as they were because that change had to keep every
response identical:

- `POST /api/hr/staff` with an unreadable leave date (`leave_start_date` etc.) is a 500: the
  parse error is not caught. It should be `400 VALIDATION_ERROR` "<field> must be in YYYY-MM-DD
  format." as on update.
- `POST /api/hr/payroll` with an unreadable `base_salary` is a 500 for the same reason; it should
  be `400` "base_salary must be numeric.".

## Name the remaining role checks as actions

Fourteen protected actions are in the policy registry (`app/services/access_policy.py`) and in
`/me` `capabilities`. About 160 routes still use `@role_required(...)`; it evaluates the same role
model, but those routes have no action name, so the frontend cannot ask about them. Name them a
few at a time (start with what the frontend gates), recording each route's current answers per
role first as `tests/test_access_matrix.py` does.

## Consolidate the duplicate unit-conversion paths

`/api/units/conversions` and `/api/v1/nutrition/units/conversions` serve the same feature
through two route functions each (GET and POST). Both now follow the same rules
(`units.list`, `units.save`); keep one path, point the frontend at it and retire the other.
