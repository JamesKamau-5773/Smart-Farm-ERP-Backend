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

## Milk list litre figures as decimal strings

Convert /api/production/yield litre figures to decimal strings to match /yield/daily.

## Production group totals per cow-day and per session (BR-034 §3, BR-029)

`GET /api/production/group-totals`: `cow_days` next to `entries` (so a day's count matches its
`/yield/daily` rows), `cow_count` on the day level, a `session` level under `day`, and
`recorded_at` (the entry time) on milk rows. Not built in Phase 1c.

## Milk records only for the farm's sessions

`farms.milking_sessions` decides the columns and the record form's choices, but
`POST /api/production/yield` still accepts any of Morning, Midday, Evening. Decide whether a
session the farm does not milk is refused (and how old records of it are shown).

## Typed technician names

`breeding_logs.technician_name` is typed text (often an AI service's name), not a person's
account, so the name rule (app/utils/person_name.py) does not apply to it. Decide whether a
phone number typed there should be refused or hidden too.

## Always save the milker

Recording form: default the milker to the signed-in user's employee so the milker is always saved explicitly (frontend + backend).
