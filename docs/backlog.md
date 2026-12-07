# Backend backlog

Agreed work that is not scheduled yet. Each item says what it is, why, and what it needs.

## Buyer statement endpoint

Partly delivered (2026-12) as `GET /api/reports/buyer-statement` (opening and closing balance,
running balance, PDF/XLSX/DOCX/CSV; see backend-endpoint-map.md). Still open: the shape below for
the WhatsApp builder (`summary` keys, per-day `consumption_breakdown`, `shift`, receipt numbers).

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

## Notification language and delivery

Notifications and their emails are in English for everyone: users have no stored language yet
(`user_language` in app/services/notification_service.py reads a `language` attribute once one
exists; both texts are already stored). Not built: WhatsApp or SMS delivery (paid), and email
preferences (opting out of notification emails).

## Phase 0B M-Pesa rebuild

Phase 0B M-Pesa rebuild (per-farm credentials, STK query verification, idempotent callbacks,
reconciliation) for customer payments. Paused: it is a later feature, not part of the current
phases. Until then the customer callback stays unrouted (287f39c, Phase 0A). Phase 4 did not wait
for it: subscription payments have their own verified flow on `app/services/daraja_client.py`,
which Phase 0B should reuse.

## Old MpesaService matches payments by phone across all farms

Old MpesaService matches payments by phone across all farms; rewrite on the new Daraja client
before Phase 0B resumes. `app/services/mpesa_service.py` (customer payments) finds the customer
by the paying phone with no farm scope, does not verify callbacks, has no STK query, idempotency
or reconciliation, and still builds HTTP responses. Since Phase 4 it uses `daraja_client` for the
token and the STK password only (tests pin its behaviour). The rewrite should follow the
subscription flow: a stored request per push, the callback matched by checkout id, confirmed by
the server's own STK query, settled under a row lock.

## Spend subscription credit

Overpayments become credit (`credit_balance_kes`), but nothing spends it: every M-Pesa payment
charges the full quote. Needs a decision on how credit is applied (lower the next STK amount, or
extend the period when the credit covers a month) and how a partly-credited payment is recorded in
the ledger.

## Direct paybill/till payments

A farm that pays from the M-Pesa menu (paybill or till, with its farm code as the account number)
instead of the app's prompt is not matched automatically; support records it by hand with
`flask subscription record-payment`. Automatic matching needs Daraja C2B (register validation and
confirmation URLs, verify them like the STK callback) and a rule for an unknown or mistyped
account number.

## Cooperative member ownership

Cows have no owner/member column, so in a cooperative workspace every member FARMER can view and
change every member's cows (edit, milk, treatments, hold/release, delete). Needs a product
decision on how cooperatives use the app before any change. Production check C6
(`production-checklist.md`, Phase 1b) counts the cooperatives and their members.

How cooperative staff add member farmers (FARMER counts as a farm administrator in a cooperative);
FARM_ADMIN can't assign FARMER until this is designed. Since Phase 1e nobody may assign a role
more powerful than their own (`member_roles_assignable_by` in `app/services/access_policy.py`), so
today only ADMIN, a single-farm FARMER and the platform admin can create FARMER members.

## Services that still build HTTP responses

13 service modules still call `jsonify` / `error_response` (listed in
`tests/test_service_layer.py`, which only lets the list shrink): account_invitation,
account_provisioning, auth, breeding_accounting, cooperative, demo_session, medical, mpesa,
nutrition, page_access, password_reset, production, vet_visit. Convert a few at a time as breeding
and HR were: pin every response with tests against the old code first (coverage shows which paths
no test reaches), then return data / raise `ApiError` and let the route build the response.

## Name the remaining role checks as actions

18 protected actions are in the policy registry (`app/services/access_policy.py`) and in the
session's `capabilities`. 162 route functions still use `@role_required(...)` (Phase 1d count);
it evaluates the same role model, but those routes have no action name, so the frontend cannot ask
about them (BR-037 named the ones the frontend gated with its own role checks).
Name them a few at a time, recording each route's current answers per role and page case first
(`WRITE_ACCESS_MATRIX=1` adds new actions to `tests/fixtures/access_matrix.json` and keeps the
recorded ones). By file:

| File | Routes |
|---|---|
| `app/api/nutrition.py` | 41 |
| `app/api/operations.py` | 31 |
| `app/api/finance.py` | 22 |
| `app/api/hr.py` | 22 |
| `app/api/inventory.py` | 12 |
| `app/api/clinical.py` | 11 |
| `app/api/reports.py` | 6 |
| `app/api/genetics.py` | 4 |
| `app/api/breeding.py` | 4 |
| `app/api/period_totals.py` | 3 |
| `app/api/milk_dispositions.py` | 2 |
| `app/api/herd.py` | 1 |
| `app/api/export.py` | 1 |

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

## Slim daily milk entries by default (BR-048)

`GET /api/production/yield/daily` sends the slim session entry only with `view=slim`; the default
is still the full entry, because the frontend's `development` branch reads the cow, bucket and date
from each entry. Once a frontend that sends `view=slim` (or falls back to the cow-day,
`normalizeDailyYieldRow` on `production-log-load`) is deployed everywhere, make slim the default and
keep `view=full` for anything that still needs the whole record.

## Subscriptions, Phase 3: admin API and outreach

An HTTP admin API for the platform admin (after two-factor authentication) over what
`flask subscription` does today: list farms with their derived status, record payments, comps,
revocations and refund notes, each audited. Plus the day-20 outreach list: farms on day 20 of
their trial, for a personal call. Builds on app/services/subscription_admin_service.py.

## Subscriptions, Phase 4: automatic M-Pesa payments

STK push from the app behind `subscription.pay` (Safaricom sandbox first), matching each callback
to its payment request by request ID, idempotent callbacks, and `MPESA_NOT_CONFIGURED` (503, reserved
today) when the server has no credentials. A matched payment writes the same ledger PAYMENT entry
the CLI writes, quoted at the farm's tier and lock. Depends on the Phase 0B rebuild above.
Customer-to-farmer M-Pesa stays paused. `SUBSCRIPTION_LAUNCH_DATE` is set only once this is live
(docs/production-checklist.md, Phase 2).

## Subscriptions, Phase 5: reminders and price-change notices

Reminders on days 7, 3 and 1 before a period ends, in the app and by email, in each user's
language; notices before a price change takes effect (a farm keeps its price until its next
renewal after the change; the effective-dated table and the amounts stored per entry already
support this). Needs a stored language per user. That also lets the WhatsApp bot answer in one
language instead of sending English and Kiswahili together.

## tenants.owner_user_id: explicit owner, set at sign-up, changed only by transfer

The workspace owner is derived as the first account created in the tenant (lowest users.id;
`tenant_owner_id` in app/services/subscription_service.py), which decides whose phone
verification starts the trial. Store it instead: a nullable `tenants.owner_user_id` (add-only
migration), set by sign-up and cooperative creation, filled from the first account for existing
farms, and changed only by an explicit ownership transfer. Needed once owners can be deactivated
or replaced: today a deactivated first account that never verified leaves its farm NOT_STARTED.
Owner by role is not an alternative: FARMER and ADMIN are not unique in a tenant.

## Sign-up names tenants "<farm> Tenant"

Both sign-up paths name a new tenant `f'{farm_name} Tenant'` when the client sends no
`tenant_name`: social sign-up (`app/services/social_login_service.py`) and phone/password sign-up
(`app/services/auth_service.py`). The name used to print as "Issued by" on receipts; template 4
prints the farm name instead, but the suffix remains wherever else the tenant name is shown. Name
the tenant after the farm in both paths (one shared default), and decide whether to rename existing
`… Tenant` tenants (a data migration, with the platform admin's say).

## Receipt language from the user's own setting (Phase 5)

Receipts (preview and PDF) take `?lang=`, then `Accept-Language`, then English
(`app/utils/language.request_language`). When `users.preferred_language` exists, fall back to it
before `Accept-Language`, in that one function; `notification_service.user_language` reads the
same setting.

## Receipt routes still on role_required

`POST /api/finance/transactions/<id>/receipt` (issue), `POST /api/finance/receipts/<id>/void` and
`GET /api/finance/receipts/<id>/audit` still use `@role_required`. Name them (`finance.receipt.issue`,
`finance.receipt.void`, `finance.receipt.audit`) the way `finance.receipt.view` was: record the
access matrix first, then switch.

## Farm-time follow-ups

Rule: farm days come from `app/utils/clock.py` only; storage is UTC. The farm-time audit fixed
every place that took a day from UTC or from the database session's time zone, and the tests now
run with the session in UTC (as on Neon) and refuse direct clock calls in app code and tests
(`tests/test_clock.py`). Left over:

* A date-time with a time of day but no zone is read as UTC: `app/services/breeding_service.py:227`
  (`observed_at`), `app/services/calving_service.py:174`, `:185` (`calving_date`),
  `app/services/animal_timeline_service.py:30` (`event_date`, via the `/events` route,
  `app/api/operations.py:1060`), and the milk history's `start_date`/`end_date`
  (`app/api/operations.py:183`, `:195`). If clients mean farm wall-clock time, those should go
  through `clock.from_farm_wall_clock`; that changes how the API reads its input, so it needs a
  contract decision first. The web frontend (`development`) never sends one: heat observations
  send a zoned ISO time (`src/components/forms/breeding/LogHeatObservationForm.jsx:41`), general
  timeline events a zoned UTC-midnight time (`src/lib/animalActionLog.js:87`, read back as the
  right farm day), calving and AI service a bare date (`src/lib/animalActionLog.js:98`,
  `src/components/forms/breeding/LogAIServiceForm.jsx:120`). Other API clients are unknown.
* General timeline events from the web frontend arrive as UTC midnight of the picked day
  (`src/lib/animalActionLog.js:87`). They read back as the right farm day; sending the bare
  `YYYY-MM-DD` instead would store them at the farm's wall-clock time like other picked days.
* The two expression indexes on the farm date (`app/models/finance.py:290`,
  `app/models/supply.py:612`) name `'Africa/Nairobi'` themselves; they match
  `clock.local_date_sql` only while `FARM_TIMEZONE` is `Africa/Nairobi`.
* `LivestockService.process_calving_event` (`app/services/livestock_service.py:107`) has no
  callers; its calving day uses `clock.to_farm_date`, but nothing exercises it.

## Personal data in logs: follow-ups

* Confirm with a dry-run test whether WhatsApp provider error text repeats the recipient number;
  mask if so (`app/services/whatsapp_message_service.py:89` logs `str(e)` after the masked number).
* Sentry events still carry exception messages, and PostgreSQL's `DETAIL:` text in them quotes stored
  values (`Key (email)=(...)`, `Failing row contains (...)`). Apply
  `app/utils/masking.redact_db_error_detail` to exception values in `app/utils/monitoring.scrub_event`.
