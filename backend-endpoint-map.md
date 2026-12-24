# Backend Endpoint Map

This is the current backend contract for the frontend integration.

## Access Model

- Protected routes require `Authorization: Bearer <token>`.
- Farm administrators (`FARMER`, `FARM_ADMIN`, `ADMIN`) pass every farm role check of their own tenant; `SUPER_ADMIN` passes none (platform routes check it separately). `GET /api/auth/me` returns `capabilities`, decided by the same rules as the routes; see [docs/contracts/capabilities.md](docs/contracts/capabilities.md).
- Tenant and farm are read from JWT claims (the tenant must still be the user's tenant in the database). A missing or invalid tenant is `401 UNAUTHENTICATED` with `details.reason`; an `X-Tenant-ID` header that disagrees with the token is `403 FORBIDDEN`. Headers never choose the scope.

## Mutation Semantics

- `400` means the request body is missing required fields or contains malformed values.
- `404` means a referenced tenant-scoped record does not exist.
- `409` means the create or update hits a tenant-scoped uniqueness conflict.
- Frontend create flows should treat `409` as a business conflict and allow the user to retry with new data.
- Every error body is `{"code": "STRING_CODE", "error": "message", "details"?: {}, "fields"?: {}}`
  (`fields`: per-field reason codes on validation errors); the codes are in
  [docs/contracts/errors.md](docs/contracts/errors.md). Token errors are `401 UNAUTHENTICATED` with
  `details.reason` (`missing`, `invalid`, `expired`, `revoked`).

## Pagination And Filters

List endpoints now support pagination using:

- `page` (default `1`)
- `per_page` (default `20`, max `200`)

Where implemented, filtering supports `q` and route-specific keys such as `status`, `category`, `movement_type`, and `flag`.

## Auth

- `POST /api/auth/login`
- `POST /api/auth/register`
- `POST /api/auth/register` request body:
	- `farm_name` (required)
	- `phone_number` (required)
	- `password` (required, min 8 chars)
	- `username` (optional; defaults to `phone_number`)
	- `tenant_name` (optional)
	- `name` (optional)
	- `tenant_type` (`single` or `cooperative`, optional)
	- `role` (optional; defaults to `FARMER`; `SUPER_ADMIN` only through the closed-by-default bootstrap)
- `POST /api/auth/switch-farm`
- `POST /api/auth/logout`
- `GET /api/auth/me` (adds `is_platform_admin`, `mfa_enrolled`, `mfa_verified`; all false for farm users)
- `GET /api/auth/status`
- `POST /api/auth/mfa/enrollment`, `POST /api/auth/mfa/enrollment/confirm`, `POST /api/auth/mfa/verify` (platform admin 2FA; see [docs/platform-admin.md](docs/platform-admin.md))

### Profile page

- `GET /api/auth/me`: the signed-in user. Besides the account and farm fields it sends `role_label`
  (the role in words), `member_since` (`YYYY-MM-DD`) and `staff_profile`
  (`{employee_id, full_name, job_title, hire_date, status}`, or null when the login has no employee record),
  and `farm_timezone`, `farm_today` (`YYYY-MM-DD`, the farm's day now) and `milking_sessions`. `name` is null
  while the account has no real name (`account_flags.name_required`).
- `PATCH /api/auth/me`: edit `name` (a real name: `NAME_REQUIRED` / `NAME_IS_PHONE` otherwise), `farm_location`, `phone_number`, `email` (send only what changes; `''` or
  null clears phone or email). A changed phone or email is unverified again; a new email is sent a
  verification link. Errors: `PHONE_IN_USE` / `EMAIL_IN_USE` (409), `INVALID_PHONE` (400), and
  `400 VALIDATION_ERROR` with `fields.name` / `fields.farm_location` = `too_long` (120 / 150 characters).
- `POST /api/auth/password`: change your own password. Body `{current_password, new_password,
  confirm_password}`; `current_password` is not needed when `account_flags.has_password` is false (Google-only
  accounts setting a first password). Success signs out every other session and returns a fresh
  `access_token` (also set as the cookie) for this one. Errors: `INVALID_CURRENT_PASSWORD` with
  `fields.current_password`; `VALIDATION_ERROR` with `fields.current_password` = `required`,
  `fields.new_password` = `required` | `unchanged`, `fields.confirm_password` = `mismatch`; `WEAK_PASSWORD`
  with `violations`; `403 PASSWORD_RESET_REQUIRED` while a forced reset is pending (use
  `POST /api/auth/change-password`); 429 after 5 attempts in 10 minutes. Demo sessions get `DEMO_READ_ONLY`.

## Subscription

Paying the farm's subscription by M-Pesa STK push (Phase 4). Contract: [docs/contracts/frontend-impact-phase-4.md](docs/contracts/frontend-impact-phase-4.md).

- `POST /api/subscription/payments` (`subscription.pay`; `Idempotency-Key` required; body `{plan: MONTHLY|YEARLY, phone?}`; `202 {payment}`)
- `GET /api/subscription/payments/<id>` (`subscription.pay`; the farm's own payments only)
- `POST /api/subscription/mpesa/callback/<token>` (Safaricom only: no session; a wrong token is `404`)

Paying by M-Pesa outside the app while the STK push is paused: the farm sends the money to the
number set in `SUBSCRIPTION_MANUAL_MPESA_*` (none set: `503 MANUAL_PAYMENT_NOT_CONFIGURED`), then
enters its M-Pesa code. The claim credits no time until the platform admin approves it.

- `GET /api/subscription/manual-payments` (`subscription.pay`; `200 {instructions, prompt_available, claims}`; `instructions` is `null` when not set up; `prompt_available` says whether the in-app M-Pesa prompt is set up)
- `POST /api/subscription/manual-payments` (`subscription.pay`; allowed in `READ_ONLY`; body `{plan: MONTHLY|YEARLY, mpesa_code, amount_kes, paid_on?}`; `201 {claim}`; `409 PAYMENT_CLAIM_PENDING` | `PAYMENT_CLAIM_DUPLICATE_CODE`, `422 PAYMENT_CLAIM_BELOW_QUOTE`)
- `GET /api/subscription/admin/payment-claims` (platform admin; `?status=PENDING|APPROVED|REJECTED`, default `PENDING`; `200 {claims}`, each with `farm`)
- `POST /api/subscription/admin/payment-claims/<id>/approve` (platform admin; writes the ledger PAYMENT; `409 PAYMENT_CLAIM_ALREADY_DECIDED`)
- `POST /api/subscription/admin/payment-claims/<id>/reject` (platform admin; body `{reason}`, at least 10 characters)

## HR

- `POST /api/hr/staff`
- `POST /api/hr/employees`
- `GET /api/hr/staff`
- `GET /api/hr/employees`
- `GET /api/hr/staff/<staff_id>`
- `GET /api/hr/employees/<staff_id>`
- `PATCH /api/hr/staff/<staff_id>`
- `PATCH /api/hr/employees/<staff_id>`
- `POST /api/hr/staff/<staff_id>/verify-return`
- `POST /api/hr/employees/<staff_id>/verify-return`
- `POST /api/hr/payroll`
- `POST /api/hr/payroll-records`
- `GET /api/hr/payroll`
- `GET /api/hr/payroll-records`
- `POST /api/hr/payroll/runs`
- `GET /api/hr/payroll/runs`
- `GET /api/hr/payroll/runs/<run_id>`

## Frontend-Critical Livestock/Operations Routes

- `GET /api/herd`
- `POST /api/herd`
- `GET /api/herd/<cow_id>`
- `PATCH /api/herd/<cow_id>`
- `DELETE /api/herd/<cow_id>`
- `GET /api/herd/genetic-progress`
- `GET /api/animals/<cow_id>`
- `PATCH /api/animals/<cow_id>`
- `GET /api/animals/<cow_id>/milk-history`
- `GET /api/animals/<cow_id>/events`
- `POST /api/animals/<cow_id>/events`
- `GET /api/production/milk-drop-alerts`
- `POST /api/production/milk-drop-alerts/<alert_id>/investigate`

`POST /api/herd` accepts `tag_number` and `date_of_birth` as the canonical fields. For frontend compatibility, the backend also accepts `id`/`tag`/`tagNumber` for the tag and `dob`/`dateOfBirth` for the birth date.

### Herd create schema

Request body:

```json
{
	"tag_number": "C-002",
	"name": "Ruby",
	"breed_status": "Foundation",
	"date_of_birth": "2026-07-01"
}
```

Frontend aliases accepted by the backend:

- `id`, `tag`, `tagNumber` -> `tag_number`
- `dob`, `dateOfBirth` -> `date_of_birth`

Response body:

```json
{
	"id": 7,
	"tag": "C-002",
	"tag_number": "C-002",
	"name": "Ruby",
	"dob": "2026-07-01",
	"date_of_birth": "2026-07-01",
	"current_status": "Lactating"
}
```

Conflict behavior:

- `409` when `tag_number` already exists for the tenant
- `400` when `tag_number` or `date_of_birth` is missing/invalid

The browser payload `{ id, name, breed, dob, hasCalved }` is accepted because `id` maps to `tag_number` and `dob` maps to `date_of_birth`. `breed` is treated as an alias for `breed_status`; if omitted, the backend defaults to `Foundation`.

## Frontend-Critical Clinical/Safety Routes

- `POST /api/clinical/cows/<cow_id>/medical`
- `POST /api/clinical/livestock/<cow_id>/medical`
- `PUT /api/clinical/cows/<cow_id>/hardlock`
- `PUT /api/clinical/livestock/<cow_id>/hardlock`
- `GET /api/safety/dashboard`
- `GET /api/veterinary/hardlocks/active`
- `GET /api/medical/records`
- `POST /api/medical/records`

## Other Operations Routes

- `POST /api/operations/cows/<cow_id>/milk`
- `POST /api/operations/livestock/<cow_id>/milk`
- `POST /api/operations/semen-inventory`
- `GET /api/operations/semen-inventory`
- `POST /api/operations/breeding-logs`
- `PUT /api/operations/breeding-logs/<log_id>/status`
- `GET /api/operations/breeding/performance`
- `GET /api/production/yield`
- `POST /api/production/yield`
- `GET /api/production/yield/<log_id>`
- `DELETE /api/production/yield/<log_id>`
- `PATCH /api/production/yield/<log_id>/verify` (the record, plus `day_status`: its cow-day's status after the verify, BR-047; see `docs/contracts/production-log.md`)
- `GET /api/production/yield/daily` (one row per cow per farm day; same filters, paging and summary as the list; `view=slim` sends the slim session entry, BR-048)
- `GET /api/farm/settings`, `PATCH /api/farm/settings` (`milking_sessions`; changing them needs `farm.settings.update`)
- `GET /api/production/summary` (with `period=week|month|year`: period totals, see `docs/contracts/period-totals.md`)
- `GET /api/production/group-totals`
- `GET /api/v1/breeding/heats-due?days=7` (1 to 30): cows whose predicted heat window is open or opens within `days` days: `{as_of, days, count, items: [{cow_id, name, tag_number, window_start, window_end, days_until_start (negative when open), is_open, basis}]}`, soonest first. Predicted from the latest heat observation or insemination (`app/services/heat_alert_service.py`); confirmed pregnant, sold, dead and inactive cows are left out. Access: action `breeding.heats_due.view` (owner, farm admins, managers, supervisors, farm hands, vets, and any role granted the breeding page). It is its own gate: like `POST /api/v1/breeding/heat-observations` and unlike every other `/api/v1/breeding/*` route it does not need the breeding page, so farm hands can see heat alerts (they still get no notifications). Allowed on a READ_ONLY farm (a read).
- `POST /api/v1/breeding/heat-observations` `{cow_id (id, tag or name), observed_at (ISO date-time; no time zone means UTC), intensity? (LOW, MEDIUM default, HIGH), signs? [strings], notes?}` → 201 `{id, cow_id, observed_at, intensity, signs, notes, next_window_start, next_window_end, breeding_log_id (always null here), created_by}`. Predicts the next heat window (day 18 to 24) and adds a `heat_observation` event to the cow's timeline; nothing else changes. `created_by` is the signed-in user. A cow of another farm is 404. Only for a cow still in the herd, for every role: an archived, sold or dead cow is 400 `VALIDATION_ERROR` with `fields.cow_id = not_in_herd`. `observed_at` on a later farm day than today (Africa/Nairobi calendar) is 400 `VALIDATION_ERROR` with `fields.observed_at = in_future`; back-dated observations are accepted. Access: action `breeding.heat_observation.create` (same roles as `breeding.heats_due.view`), its own gate (no breeding page needed). Refused on a READ_ONLY farm like every write. `GET /api/v1/breeding/heat-observations?cow_id=` stays behind the breeding page.
- `GET /api/v1/notifications?page=&per_page=`: the farm's notifications for the signed-in user, unread first then newest: `{items: [{id, kind, message, cow_id, breeding_log_id, related_date, created_at, read, read_at}], unread_count, language, meta}`. `kind` is `RETURN_TO_HEAT_CHECK`, `PREGNANCY_CHECK_DUE`, `HEAT_WINDOW_OPENS_TOMORROW` or `HEAT_WINDOW_OPENS_TODAY`; `message` is in the user's language (English until users have a stored language). Read state is per user.
- `PATCH /api/v1/notifications/<id>/read` (the item plus `unread_count`; 404 for another farm's) and `PATCH /api/v1/notifications/read-all` (`{marked_read, unread_count}`). Access for all three: action `notifications.view` (owner, farm admins, staff with the breeding page). Allowed on a READ_ONLY farm (the user's own read state).
- `GET /api/breeding` (also `/api/operations/breeding-logs`): each item has `days_post_ai` (null only without an AI date), `return_to_heat_check_date`, `return_to_heat_check_due` (no outcome recorded, day 21 to 44) and `pregnancy_check_due` (no outcome recorded, day 45 on); `summary` has the herd-wide `return_to_heat_check_due_count` and `pregnancy_check_due_count`. The days are `ReproductionService.RETURN_TO_HEAT_CHECK_DAYS` and `PREGNANCY_CHECK_DAYS`; `pregnancy_check_date` is AI + 45 days. Insemination create, update, status and outcome responses carry the same per-record fields.
- `POST /api/breeding`
- `PATCH /api/breeding/<log_id>`
- `GET /api/lab/entries`
- `POST /api/lab/entries`
- `GET /api/clerk/entries`
- `POST /api/clerk/entries`

Legacy compatibility:

- Existing prefixed paths under `/api/operations/api/*` are still active for backward compatibility.

## Inventory

- `POST /api/v1/inventory/deduct`
- `GET /api/inventory/items`
- `POST /api/inventory/items`
- `PATCH /api/inventory/items/<item_id>`
- `DELETE /api/inventory/items/<item_id>`
- `GET /api/inventory/movements`
- `POST /api/inventory/movements`
- `GET /api/inventory/stock`

### Inventory item create schema

Request body:

```json
{
	"name": "hay",
	"sku": "h-001",
	"category": "Bulk Feed",
	"unit": "KG",
	"currentStock": 164,
	"reorderLevel": 10,
	"energy_mj_per_kg": 0,
	"protein_grams_per_kg": 0,
	"fiber_grams_per_kg": 0,
	"cost_per_kg": 0
}
```

Accepted aliases:

- `current_qty` -> `currentStock`
- `minimum_threshold` -> `reorderLevel`

Response body:

```json
{
	"id": 1,
	"name": "hay",
	"sku": "h-001",
	"category": "Bulk Feed",
	"unit": "KG",
	"reorderLevel": 10.0,
	"currentStock": 164.0
}
```

Conflict behavior:

- `409` when `name` or `sku` already exists for the tenant
- `400` when `name`, `category`, or `unit` is missing

Frontend should treat `409` as a duplicate-item conflict, not a transport failure.

## Finance

- `GET /api/finance/customers`
- `POST /api/finance/customers`
- `GET /api/finance/customers/<customer_id>`
- `PATCH /api/finance/customers/<customer_id>` (`{"is_active": false}` archives)
- `DELETE /api/finance/customers/<customer_id>` (BR-007): `409 CUSTOMER_HAS_HISTORY` (with `can_archive: true`) while deliveries or payments exist, `409 CUSTOMER_HAS_BALANCE` while a balance is owed; history is never deleted
- `POST /api/finance/customers/<customer_id>/payments`
- `POST /api/finance/customers/<customer_id>/adjustments`: corrects a balance or enters an opening one (`docs/contracts/deliveries.md`)
- `POST /api/finance/transactions/<transaction_id>/convert-to-payment`: income that names a buyer becomes that buyer's payment
- `GET /api/finance/deliveries/preview`: amount and new balance before saving (`docs/contracts/deliveries.md`)
- `GET /api/finance/ledger` (filters: `type`, `category`, `search`, `date_from`, `date_to`; each item carries `bucket`)
- `GET /api/ledger/summary` (also `/api/finance/ledger/summary`)
- `GET /api/ledger/group-totals` (also `/api/finance/ledger/group-totals`)
- `POST /api/finance/ledger`
- `POST /api/finance/transactions/<transaction_id>/receipt`
- `GET /api/finance/receipts/<receipt_id>`
- `GET /api/finance/receipts/<receipt_id>/pdf`
- `GET /api/finance/receipts/<receipt_id>/preview`
- `POST /api/finance/receipts/<receipt_id>/void`
- `GET /api/finance/receipts/<receipt_id>/audit`
- `GET /api/finance/buyers` (also `/api/buyers`): `status=active` (default), `archived` or `all`
- `POST /api/finance/buyers`
- `GET /api/finance/buyers/<buyer_id>` (also `/api/buyers/<buyer_id>`): the same object as one item of the buyer list; archived buyers too; `404 NOT_FOUND` otherwise
- `PATCH /api/finance/buyers/<buyer_id>`: `name`, `contact` (or `phone_number`), `whatsapp`, `buyer_type` (or `type`), `agreed_rate_per_liter` (or `rate_per_liter`), `is_active`; `balance`, `current_balance` and `payment_status` are refused (`400`); a name already used is `409 CONFLICT`
- `POST /api/finance/buyers/<buyer_id>/payments`
- Not available: buyer invoices (see docs/backlog.md).
- `GET /api/reports/milk-inventory?start_date=&end_date=&group_by=day|week|month`: `group_by` (default `day`; weeks are ISO weeks from Monday) adds `groups` (`key`, `label`, `start_date`, `end_date` clipped to the range, `total_produced`, `total_sold`, `total_unsold`, newest first) and echoes `group_by`; `summary` holds the grand totals and `daily_records` is unchanged. Another `group_by` is `400 VALIDATION_ERROR` (`fields.group_by`).
- `GET /api/reports/buyer-statement?buyer_id=&start_date=&end_date=&format=`: one buyer's statement: opening balance, every sale and payment in date order with a running balance, period totals, closing balance (default period: this month). The balance stored today is the anchor, so the statement always closes on what the Buyers page shows.
- `GET /api/reports/farm-performance?start_date=&end_date=&format=`: herd, production, finance (cash basis, costs by category), unit economics (as `GET /api/reports/dairy-unit-economics`) and a month-by-month table for a bank or SACCO. Default: the last 12 calendar months; at most 24 months (`400 VALIDATION_ERROR`, `fields.start_date = range_too_long`).
- Both reports: `format` is `json` (default; a format-neutral report of sections, figures and tables with units), `pdf`, `xlsx` (one sheet per section, numeric cells), `docx` or `csv` (statement lines / month-by-month table). An unknown format is `400 VALIDATION_ERROR` with `fields.format` and `allowed_formats`. Files are `statement_<buyer>_<start>_<end>.<ext>` and `farm_performance_<start>_<end>.<ext>`, sent with `Cache-Control: no-store`. Access: action `reports.financial` (farm owner and admins, or staff granted the finance page; the reports page gate also applies). The demo can view JSON but not download files (`DEMO_FEATURE_UNAVAILABLE`).
- `GET /statements/<token>`: disabled (BR-016). Always `404 { "code": "STATEMENT_LINK_INVALID" }` until opaque statement links exist.
- M-Pesa: there is no STK push route, and the STK callback (/mpesa/callback) is not routed until callbacks are verified (Phase 0B).

Posted revenue and payment transactions atomically issue one immutable, tenant- and farm-scoped receipt. Its sequence-backed `RCPT-YYYY-######` number is distinct from the submitted payment reference. The initially rendered PDF bytes and SHA-256 are retained; downloads never rerender the artifact. Corrections void the receipt with a reason and audit event rather than editing or deleting it. Expense and draft transactions are not eligible.

Expense ledger creation requires `paid_to`. Current frontend clients also require `item_name` and a positive numeric `quantity`; these identify the purchased commodity and amount independently from the supplier and free-text `description`. The nullable backend fields preserve compatibility with older clients and are returned on ledger transaction responses.

Expense requests may include `cost_class`: `COGS`, `CUSTOMER_ACQUISITION`, `OPERATING`, or `CAPITAL`. The UI aliases `production_cost`, `customer_acquisition`, `operating_cost`, and `capital_expenditure` are normalized to those canonical values before persistence. Older clients that omit the field receive category-based defaults. `GET /api/reports/dairy-unit-economics` uses posted `COGS` to allocate production cost per sold litre and returns observed contribution as `realized_ltv_kes`/`ltv_kes`; assumption-based lifespan projection is returned separately as `forecast_ltv_kes`. CAC uses only classified customer-acquisition expenses unless explicitly overridden.

### Finance create schemas

Buyer create request:

```json
{
	"name": "Kisii Dairy",
	"agreed_rate_per_liter": 55,
	"is_active": true
}
```

Buyer response:

```json
{
	"id": 3,
	"name": "Kisii Dairy"
}
```

Conflict behavior:

- `409` when buyer name already exists for the tenant

Customer create request:

```json
{
	"name": "Mary",
	"phone_number": "254712345678",
	"account_balance": 0,
	"daily_contract_liters": 0,
	"is_active": true
}
```

Customer response:

```json
{
	"id": 5,
	"name": "Mary",
	"phone_number": "254712345678",
	"account_balance": 0.0,
	"daily_contract_liters": 0.0,
	"is_active": true
}
```

Conflict behavior:

- `409` when phone number already exists for the tenant

Ledger entry create request:

```json
{
	"transaction_type": "Expense",
	"category": "Feed Purchase",
	"amount": 1000,
	"reference_code": "REF-123",
	"description": "Morning feed",
	"customer_id": null
}
```

## Dashboard

- `GET /api/v1/dashboard/summary`
- `GET /api/production/summary`

Dashboard tenant scope behavior:

- `/api/v1/dashboard/summary` and `/api/production/summary` resolve tenant scope from JWT request context.
- Optional compatibility check: `X-Tenant-ID` can be supplied and must match the authenticated tenant.
- The client does not need to pass `tenant_id` as a query parameter.

## Breeding Alias

- `PATCH /api/v1/breeding/insemination/<log_id>/outcome`

## Feeding Group Quantities

- `GET /api/v1/nutrition/feeding-groups/profiles`
- `PUT /api/v1/nutrition/feeding-groups/profiles/<feeding_group>`
- `GET /api/v1/nutrition/herd/feeding-plan/by-group`
- `PATCH /api/feed/recipes/<recipe_id>` configures total-ration/concentrate basis and optional bucket/scoop calibration.

The group plan returns kg/head/day, kg/head/feeding, daily group batch, batch/feeding, scaled recipe ingredients, and calibrated physical measures. Kilograms remain authoritative.

### Production yield create and edit schema

Yield create request:

```json
{
	"cow_id": 7,
	"amount": 18.0,
	"session": "Morning"
}
```

Yield create response:

```json
{
	"id": 55,
	"cow_id": 7,
	"cow_name": "Ruby",
	"amount": 18.0,
	"session": "Morning",
	"milkingDate": "2026-07-03",
	"status": "RECORDED"
}
```

Yield edit request (`PATCH /api/production/yield/<log_id>`):

```json
{
	"amount": 17.5,
	"session": "Evening",
	"milkingDate": "2026-07-03T16:30:00+00:00"
}
```

Sessions are `Morning`, `Midday` or `Evening` only. Input is matched case-insensitively and stored and
returned in that spelling; anything else is `400 { "code": "VALIDATION_ERROR", "fields": { "session": "invalid" } }`
on `POST` and `PATCH`.

Yield list (`GET /api/production/yield`):

- Filters: `status` (`VERIFIED` | `RECORDED` | `FLAGGED` | `ISOLATED`, or legacy `anomaly`), `session`, `search`,
  `date_from`, `date_to`. The same filters apply to `GET /api/production/summary` and
  `GET /api/production/group-totals`.
- `summary`: `total_records`, `verified_count`, `recorded_count`, `flagged_count`, `isolated_count`, `total_volume`.
  Aliases: `verifiedEntries` = verified; `pending_count` / `pendingEntries` = recorded, not yet verified;
  `flaggedEntries`; `totalVolume`.
- Each row always has `session`, `milkingDate`, `status` and `recorded_via` (`app` | `whatsapp` | `import`).
- People: `milker_id` / `milker_name` is the employee who milked, when one was named; with no
  `milker_id`, `milker_name` is the person who entered the record. `recorded_by_name` is who entered it.
  `POST` and `PATCH` take an optional `milker_id` (an employee id on this farm; `null` on `PATCH` clears
  it); anything else is `400 { "code": "VALIDATION_ERROR", "fields": { "milker_id": "invalid" } }`.
- Milker picker: `GET /api/production/milkers` lists the farm's current employees (on leave included,
  offboarded and inactive left out) as `{id, name, job_title, status, is_me}`, sorted by name. Open to every
  role that records milk (the staff list `GET /api/hr/employees` is owners only), so it carries no pay, ID or
  contact details. `is_me` marks the caller's own employee record, the natural default.
- Against the cow's average (BR-025): `avg_litres` is the cow's average for the **same session** over
  the 7 days before this record (the milk-drop rule's baseline); `vs_avg_litres` is this record's litres
  minus it (1 dp). Both null when the cow has no record of that session in the window.
  `significant_drop` is the drop rule's verdict (more than 15% below that average), the same verdict that
  sets `FLAGGED` and raises the milk-drop alert. Records entered before 2026-11-20 keep the verdict of
  the earlier rule (7 days, all sessions) unless they are edited.
- Editing a record's `amount`, `session` or `milkingDate` judges it again: the flag and status follow
  (a verified record stays `VERIFIED`), a new drop raises an alert, and a record that is no longer a drop
  closes its day's `OPEN` alert, unless another record that day is still a drop. Alerts already
  `INVESTIGATING` are left alone. The `PATCH` response carries `significant_drop`.

Calf feedings (`GET /api/production/milk-dispositions?date=&date_from=&date_to=&calf_id=&limit=`):
`items` (newest first; at most `limit`, 1 to 200), `count` and `total_liters` (sum of `liters`, 1 dp),
both over every feeding the filters match whatever `limit` (BR-049; see `docs/contracts/production-log.md`).

Yield detail response (`GET /api/production/yield/<log_id>`) includes:

- `cow_id`
- `cow_name`
- `breed`
- `average`
- `peak`
- `sessions` (animal session history)

## Nutrition And Feed

### Feed Schedule & Per-Cow Yield Targets (NEW)

- `POST /api/v1/feed/calculate-schedule` - Legacy herd-level calculation
- `POST /api/v1/animals/<cow_id>/yield-target` - Set/update cow milk target
- `GET /api/v1/animals/<cow_id>/yield-target` - Get cow milk target
- `PATCH /api/v1/animals/<cow_id>/yield-target` - Update cow target fields
- `DELETE /api/v1/animals/<cow_id>/yield-target` - Deactivate cow target
- `GET /api/v1/herd/yield-targets` - List all active yield targets
- `GET /api/v1/herd/feeding-plan/from-targets` - Calculate plan from saved targets (LACTATING cows only)
- `POST /api/v1/herd/feeding-plan/custom` - Calculate plan from custom cow targets

### Nutrition & Feed Batch Management

- `POST /api/v1/nutrition/batches`
- `POST /api/v1/nutrition/batches/<batch_id>/consumption-events`
- `GET /api/v1/nutrition/analytics/feed-cost-efficiency`
- `GET /api/v1/nutrition/analytics/feed-cost-by-group`
- `GET /api/v1/nutrition/analytics/active-batch-roi-trend-weekly`
- `GET /api/v1/nutrition/dashboard`
- `GET /api/nutrition/dashboard`
- `GET /api/v1/nutrition/recipes`
- `POST /api/v1/nutrition/recipes`
- `PATCH /api/v1/nutrition/recipes/<recipe_id>`
- `DELETE /api/v1/nutrition/recipes/<recipe_id>`
- `GET /api/feed/recipes`
- `POST /api/feed/recipes`
- `PATCH /api/feed/recipes/<recipe_id>`
- `DELETE /api/feed/recipes/<recipe_id>`
- `POST /api/v1/nutrition/feed/formulate`
- `POST /api/feed/formulate`
- `GET /api/v1/nutrition/feeding-groups/profiles`
- `PUT /api/v1/nutrition/feeding-groups/profiles/<feeding_group>`
- `GET /api/v1/nutrition/herd/feeding-plan/by-group`
- `GET /api/v1/nutrition/feed-formulation/suggested-mix/by-group`
- `GET /api/v1/nutrition/units/conversions`
- `POST /api/v1/nutrition/units/conversions`
- `GET /api/units/conversions`
- `POST /api/units/conversions`
- `GET /api/v1/nutrition/feed/costing`
- `GET /api/feed/costing`

### Per-Cow Yield Target Endpoints (NEW)

#### POST /api/v1/animals/<cow_id>/yield-target
Set or update milk production target for a specific cow.

Request body:
```json
{
  "target_liters": 2.5,
  "base_herd_feed_kg": 0.5,
  "times_to_feed_daily": 2
}
```

Response (201 Created or 200 OK):
```json
{
  "id": 12,
  "cow_id": 5,
  "cow_tag": "C-001",
  "target_liters": 2.5,
  "base_herd_feed_kg": 0.5,
  "times_to_feed_daily": 2,
  "status": "Active",
  "action": "created"
}
```

Error behavior:
- `400` when `target_liters` is missing or invalid
- `400` when `times_to_feed_daily` not in {2, 3, 4}
- `400` when cow is not LACTATING or DRY status
- `400` when cow is inactive

#### GET /api/v1/animals/<cow_id>/yield-target
Retrieve yield target for a specific cow.

Response (200 OK):
```json
{
  "id": 12,
  "cow_id": 5,
  "cow_tag": "C-001",
  "cow_name": "Bessie",
  "cow_status": "Lactating",
  "target_liters": 2.5,
  "base_herd_feed_kg": 0.5,
  "times_to_feed_daily": 2,
  "status": "Active"
}
```

Error behavior:
- `404` when no yield target exists for cow

#### GET /api/v1/herd/yield-targets
List all active yield targets for the herd.

Response (200 OK):
```json
{
  "count": 3,
  "targets": [
    {
      "id": 12,
      "cow_id": 5,
      "cow_tag": "C-001",
      "cow_name": "Bessie",
      "cow_status": "Lactating",
      "target_liters": 2.5,
      "base_herd_feed_kg": 0.5,
      "times_to_feed_daily": 2,
      "status": "Active"
    }
  ]
}
```

#### PATCH /api/v1/animals/<cow_id>/yield-target
Update specific fields of a yield target (partial update).

Request body (any combination):
```json
{
  "target_liters": 3.0,
  "times_to_feed_daily": 3
}
```

Response (200 OK): Same as POST response

Error behavior:
- `400` for invalid field values
- `404` when target doesn't exist

#### DELETE /api/v1/animals/<cow_id>/yield-target
Deactivate a yield target (soft delete).

Response (200 OK):
```json
{
  "id": 12,
  "cow_id": 5,
  "cow_tag": "C-001",
  "status": "Inactive",
  "message": "Yield target for C-001 deactivated."
}
```

Error behavior:
- `404` when target doesn't exist

### Herd Feeding Plan Endpoints (NEW)

#### GET /api/v1/herd/feeding-plan/from-targets?milking_frequency=2
Calculate herd feeding plan from saved yield targets (LACTATING cows only).

Query parameters:
- `milking_frequency` (optional): Override recommended frequency with 2, 3, or 4

Response (200 OK):
```json
{
  "herd_total_target_liters": 6.3,
  "total_meal_needed_kg": 1.2,
  "total_milking_topup_kg": 0.5,
  "per_milking_session_kg": 0.25,
  "suggested_yard_feedings": 2,
  "used_milking_frequency": 2,
  "farmer_reasoning": "Standard layout. 2 daily feedings.",
  "cow_breakdown": [
    {
      "cow_id": 5,
      "cow_tag": "C-001",
      "cow_name": "Bessie",
      "target_liters": 2.5,
      "feed_allocation_kg": 0.48,
      "topup_per_session_kg": 0.12,
      "times_to_feed": 2
    }
  ],
  "active_lactating_count": 3,
  "dry_or_inactive_count": 1,
  "total_herd_count": 4
}
```

Error behavior:
- `400` when no active yield targets exist for lactating cows

#### POST /api/v1/herd/feeding-plan/custom
Calculate herd feeding plan from manually provided cow targets.

Request body:
```json
{
  "cow_targets": [
    {"cow_id": 1, "target_liters": 2.5},
    {"cow_id": 2, "target_liters": 2.0}
  ],
  "baseline_herd_meal_kg": 4.0,
  "milking_frequency": null
}
```

Response (200 OK): Same structure as `/from-targets`

Error behavior:
- `400` when `cow_targets` is empty
- `400` when any target lacks `cow_id` or `target_liters`
- `400` when `target_liters` is not > 0

### Nutrition create schemas

Recipe create request:

```json
{
	"name": "Winter Mix",
	"target_protein_percentage": 18,
	"is_active": true,
	"ingredients": [
		{
			"inventory_item_id": 1,
			"inclusion_percentage": 100
		}
	]
}
```

Conflict / validation behavior:

- `404` when an ingredient `inventory_item_id` does not exist for the tenant
- `409` when the recipe insert hits a tenant-scoped uniqueness conflict

Unit conversion create request:

```json
{
	"item_id": 1,
	"unit_name": "Bag",
	"kg_equivalent": 50
}
```

Conflict behavior:

- `409` when the unit conversion already exists for the tenant

Batch create request:

```json
{
	"batchName": "June Feed Mix A",
	"formulaId": null,
	"isSavedAsTemplate": false,
	"formulaName": "June Feed Mix A",
	"totalWeight": 100,
	"totalCost": 6200,
	"costPerKg": 62,
	"ingredients": [
		{
			"ingredientId": 1,
			"weight": 60,
			"percentage": 60,
			"lockedCostPerKg": 55
		}
	]
}
```

Validation behavior:

- `400` for malformed totals or ingredient data
- `404` when `formulaId` or ingredient references are invalid for the tenant
- `409` when a tenant-scoped uniqueness violation occurs during save

## Tenant, Export, Tasking

- `GET /api/tenant/profile`
- `POST /api/tenant/cooperatives` (platform admin only, 2FA-verified session)
- `POST /api/tenant/cooperatives/<cooperative_id>/members` (platform admin only)
- `POST /api/tenant/cooperatives/<cooperative_id>/members/bulk` (platform admin only)
- `POST /api/tenant/members/invite`, `POST /api/tenant/members/import` (farm owner, `FARM_ADMIN` or cooperative `ADMIN`, own tenant only)
- `GET /uploads/<path>` (signed-in users of the owning tenant; 401 anonymous, 404 otherwise)
- `GET /api/v1/export/animal/<animal_id>/pdf`
- `POST /api/v1/tasks/<routine_id>/complete`
- `GET /api/routine/plans`
- `POST /api/routine/plans`
