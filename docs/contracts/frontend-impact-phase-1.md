# Backend Phase 1: changes the frontend may notice

Every response change from backend Phase 1 that the frontend could see. Codes are listed in
[errors.md](errors.md). Nothing here removes a field the frontend reads today unless it says so.

## 1. Error responses: one envelope

Every error now has this shape, from every route, gate and framework handler:

```json
{ "code": "STRING_CODE", "error": "Human-readable English message", "details": { } }
```

- `code` is **always a string**. Translate by `code`.
- `error` texts are unchanged wherever a response already had one.
- `details` is optional.
- Extra top-level fields that some errors already had (`fields`, `violations`, `can_archive`,
  `demo`, `loan_balance`, `shortages`, `existing_log_id`, `message`, …) are still there.

| Before | After |
|---|---|
| 404, 413 and 500 handlers: `{"error": "...", "code": 404}` (integer `code`) | `{"code": "NOT_FOUND", "error": "Resource not found."}`: same texts, string codes `NOT_FOUND`, `PAYLOAD_TOO_LARGE`, `INTERNAL_ERROR` |
| Other framework HTTP errors (405, malformed JSON body, `abort(...)`, 415, ...): `{"code": 400, "name": "Bad Request", "description": "..."}`, **no `error` field** | `{"code": "VALIDATION_ERROR", "error": "<the old description>"}`; `name` and `description` are gone. 405 is `{"code": "METHOD_NOT_ALLOWED", "error": "Method not allowed for this endpoint."}` |
| Plain `{"error": "..."}` from routes outside the finance, HR, inventory, feed, nutrition, clinical and period-totals blueprints (no `code`) | Same `error`, plus a `code` from the status: 400 `VALIDATION_ERROR`, 401 `UNAUTHENTICATED`, 403 `FORBIDDEN`, 404 `NOT_FOUND`, 409 `CONFLICT`, 422 `UNPROCESSABLE`, 500 `INTERNAL_ERROR`, 502 `UPSTREAM_ERROR`, 503 `SERVICE_UNAVAILABLE`. (Those seven blueprints already added these codes.) |
| Idempotency errors: `{"code": "IDEMPOTENCY_KEY_REUSED", "message": "..."}`, **no `error` field** | Same `code` and `message`, plus `error` with the same text |
| Calving (`POST /api/breeding/calving`, `/api/breeding/cows/<id>/calving` and the calving timeline event): `{"error": "..."}` | Same `error`, plus `code` (`VALIDATION_ERROR`, `NOT_FOUND`, `CONFLICT`, `INTERNAL_ERROR`) |
| Genetic trait scores, nothing saved: 422 `{"errors": [...]}`, **no `error` field** | 422 `{"code": "UNPROCESSABLE", "error": "No trait scores were saved.", "errors": [...]}` (the only new message text) |

Demo and platform-admin denials (`DEMO_READ_ONLY`, `DEMO_FEATURE_UNAVAILABLE` with `demo: true`,
`MFA_REQUIRED`, `PLATFORM_SCOPE`) are unchanged.

## 2. Token errors

Previously flask-jwt-extended answered `{"msg": "..."}`: 401 for a missing, expired or revoked
token and **422** for a malformed one.

Now all of them are **401** with:

```json
{ "code": "UNAUTHENTICATED", "error": "Token has expired", "details": { "reason": "expired" } }
```

`details.reason` is `missing`, `invalid`, `expired` or `revoked`. The `msg` field is gone; the text
is in `error`.

Impact: `AuthContext` treats 401/403 on `/api/auth/me` as "session ended". A malformed token used
to get 422 (ignored); it now ends the session, which is the intended behaviour.

## 3. New codes

| Code | Status | When |
|---|---|---|
| `CUSTOMER_HAS_HISTORY` | 409 | Deleting a customer with deliveries or payments; `can_archive: true` |
| `CUSTOMER_HAS_BALANCE` | 409 | Deleting a customer with a non-zero balance |
| `FILE_NOT_AVAILABLE` | 404 | `GET /uploads/...` for a missing file or another farm's file (text still "Resource not found."): show a placeholder |
| `STORAGE_NOT_CONFIGURED` | 503 | An upload in production when file storage (Cloudinary) is not configured; nothing was saved |
| `METHOD_NOT_ALLOWED` | 405 | Wrong HTTP method for a path |
| `UPSTREAM_ERROR`, `SERVICE_UNAVAILABLE` | 502, 503 | Status-derived codes for errors that had none |
| `SUBSCRIPTION_READ_ONLY` | 402 | **Reserved, not returned yet.** Trial or paid period ended: view and export only |
| `SUBSCRIPTION_GRACE` | — | **Reserved, not returned yet.** Informational: in the grace period |
| `MPESA_NOT_CONFIGURED` | 503 | **Reserved, not returned yet.** M-Pesa payments not configured |

`PLAN_LIMIT_REACHED`, `FEATURE_NOT_IN_PLAN` and `SUBSCRIPTION_EXPIRED` are **not** backend codes;
the frontend can drop them (frontend Phase 2).

## 4. New routes (the frontend already calls them)

### `DELETE /api/customers/<id>` (also `/api/finance/customers/<id>`), BR-007

| Status | Body |
|---|---|
| 200 | `{"id": 7, "deleted": true, "message": "Customer Wanjiku Kiosk deleted successfully."}` |
| 404 | `{"code": "NOT_FOUND", "error": "Customer not found."}` |
| 409 | `{"code": "CUSTOMER_HAS_HISTORY", "error": "Cannot delete customer …: deliveries or payments are recorded. Archive the customer instead.", "can_archive": true}` |
| 409 | `{"code": "CUSTOMER_HAS_BALANCE", "error": "Cannot delete customer …: the balance is KES 3,700.00. Settle or write off the balance first."}` |

Archive = `PATCH /api/customers/<id>` with `{"is_active": false}`. This now works; before, the
backend ignored `is_active`.

### `POST /api/buyers` (also `/api/finance/buyers`)

Body: `name`, `rate_per_liter` (or `agreed_rate_per_liter`), optional `contact`, `type`
(or `buyer_type`), `whatsapp`, `farm_id`, `opening_balance`. A client-sent `balance` is ignored.
`201` returns the same buyer object as `GET /api/buyers`. Errors: `400 VALIDATION_ERROR`,
`409 CONFLICT` (name already used), `403` for roles other than the owner/admins.

## 5. Other response changes

- **`POST /api/tenant/cooperatives`** no longer returns `access_token` or the new admin's session
  fields (`sub`, `role`, `page_access`, `available_farms`, `auth_state`, …). It returns the
  cooperative fields, `admin` and a new `farm: {id, name}`. The cooperative admin signs in with
  their own credentials. (The setup page reads only the cooperative id.)
- **Buyer sales (`SalesLedger`)**: a partly paid sale now has `payment_status: "PARTIALLY_PAID"`
  and keeps its original `total_cost`; the payment is in `amount_paid`. Before, the amount still
  owed overwrote `total_cost` and the status stayed `UNPAID`. Buyer balances are unchanged.
- **"Today" is the farm's day (Africa/Nairobi)** everywhere: dashboard, production summary,
  milk inventory, reports' default date ranges and per-day buckets, milk history date filters.
  Between 00:00 and 03:00 EAT these used to show the previous day, and daily totals ran
  03:00–03:00 EAT; they now run 00:00–24:00 EAT.
- **Every response has an `X-Request-ID` header.** Quote it in support reports.

---

# Phase 1b

## B1. Single buyer: `GET` and `PATCH /api/buyers/<id>` (also `/api/finance/buyers/<id>`)

- `GET` returns the same object as one item of the buyer list (`financeApi.getBuyerProfile`),
  archived buyers included. Another farm's buyer or an unknown id: `404 NOT_FOUND`
  "Buyer not found.". Same access as the list.
- `PATCH` accepts `name`, `contact` (or `phone_number`), `whatsapp`, `buyer_type` (or `type`),
  `agreed_rate_per_liter` (or `rate_per_liter`) and `is_active` (a boolean), and returns the
  buyer. `balance`, `current_balance` and `payment_status` are refused (`400`); a name already used
  by another buyer of the farm, archived ones too, is `409 CONFLICT`. Farm owners and admins only.
- Not built: buyer invoices and statements (the frontend never called them).

## B2. No internal details in errors

A `500` now always says `{"code": "INTERNAL_ERROR", "error": "An unexpected internal server error
occurred."}`; the details go to the server log with the request id (`X-Request-ID`). Messages
that changed:

| Where | Before | After |
|---|---|---|
| Record calving, 500 | `Failed to record calving event: <exception text>` | `An unexpected internal server error occurred.` |
| Record insemination with its expense, 500 | `<exception text>` | `An unexpected internal server error occurred.` |
| Sign-in, session could not be built, 500 | `<exception text>` | `An unexpected internal server error occurred.` |
| Save routine plan, bad time, 400 | `Invalid data format: Invalid isoformat string: '25:00'` | `Invalid data format: start_time for task '<title>' must be in 'HH:MM:SS' format.` |
| Save routine plan, other bad data, 400 | `Invalid data format: <Python error text>` | `Invalid data format.` (the plan's own messages, e.g. a missing title, are unchanged) |
| Create buyer, bad rate, 400 | `agreed_rate_per_liter must be a positive number: <Python error text>` | `agreed_rate_per_liter must be a positive number.` |
| Create buyer, bad opening balance, 400 | `Invalid opening_balance: <Python error text>` | `opening_balance must be a number of 0 or more.` |
| Update buyer, bad rate, 400 | `Invalid agreed_rate_per_liter: <Python error text>` | `agreed_rate_per_liter must be a positive number.` |

Codes are unchanged, so translations keyed by code keep working.

## B3. One tenant check

Every route reads the farm workspace (tenant) the same way: from the session token, in the form
the backend issues (`tenant_<n>`), and only while the signed-in user still belongs to it.

- **Missing or invalid tenant: one response everywhere.** Before, the same situation answered
  `400 VALIDATION_ERROR` with one of "Missing or invalid tenant in token.", "Missing or invalid
  tenant context.", "Tenant context is missing." or "Missing tenant context." (and `403` on the
  dashboard summary). Now it is always:

  ```json
  { "code": "UNAUTHENTICATED", "error": "Missing or invalid tenant in token.", "details": { "reason": "tenant_missing" } }
  ```

  `details.reason` is `tenant_missing`, `tenant_invalid` or `tenant_changed` (the user was moved
  to another workspace after signing in). Treat it like the other `401`s: the session has ended.
  Sessions the backend issues always carry a valid tenant, so this only happens to a stale or
  tampered session.
- **`X-Tenant-ID` that disagrees with the session: `403 FORBIDDEN` "Tenant context mismatch." on
  every route** (before: the dashboard summary only). An unreadable value is `400 VALIDATION_ERROR`
  "Invalid X-Tenant-ID header.". The frontend sends the session's own `tenant_id`, so nothing
  changes for it; after switching account, update the header before the next request.
- Routes that used to find nothing for a token without a tenant (for example a ledger entry's
  attachments, the inventory standards list) now answer the `401` above.

## B4. Demo farm numbers

The demo's buyer sales and payments now follow the app's accounting: each sale is charged in full
(`total_cost`), payments are applied to the oldest unpaid sales, and `payment_status` is `PAID`,
`PARTIALLY_PAID` or `UNPAID` accordingly. The cooperative pays monthly (this month is open), the
hotel weekly (its last payment was partial, so one sale is part-paid). Buyer balances match the
ledger exactly. Only the numbers change; no field or route changes.

## B5. Breeding and staff routes: responses unchanged

The breeding and HR services no longer build HTTP responses; the routes do. Every status, code,
message and body is the same (pinned by tests written against the old code), with one exception,
an internal-detail fix in the spirit of B2:

| Where | Before | After |
|---|---|---|
| Register staff, unreadable `loan_balance` or `monthly_deduction`, 400 | `[<class 'decimal.ConversionSyntax'>]` | `loan_balance and monthly_deduction must be numeric.` |

## B6. Readable `Retry-After` and `X-Request-ID`

Cross-origin responses to the frontend's origins now send
`Access-Control-Expose-Headers: Retry-After, X-Request-ID`, so the browser lets JavaScript read
them: the wait countdown on a `429` (`authErrorMessages.js`) gets its seconds from `Retry-After`
instead of falling back, and support screens can show the request id. `X-RateLimit-*` stay
unexposed.

## B7. `capabilities` on `GET /api/auth/me`

`/me` now returns `capabilities`: the protected actions the signed-in user may take, decided by
the same registry the routes use (`app/services/access_policy.py`), so a button shown by
capability is a request the server accepts. The names and rules are in
[capabilities.md](capabilities.md):

`inventory.item.archive`, `inventory.item.restore`, `ledger.correct`, `ledger.receipt_photo.add`,
`members.invite`, `milk.hold.record`, `milk.release`, `milk.test.record`,
`production.yield.verify`, `staff.onboard`, `staff.password_reset`, `tasks.complete`,
`units.list`, `units.save`.

Replace the role checks in `permissions.js`, `SafetyDashboard.jsx`, `useLedgerRecordActions.js`
and `Sidebar.jsx` with `capabilities.includes(...)`. Two places where the frontend's role check
disagreed with what the backend has always allowed:

- **Release milk** (`milk.release`): the frontend showed it to FARMER only, while the backend
  also accepted any role with the `medical` page. The rule has since changed (see B9).
- **Record a milk hold or test** (`milk.hold.record`, `milk.test.record`): the frontend shows
  them to farm hands, but a farm hand's default page access has no `safety` page, so the backend
  refuses them unless the owner grants it.

The public demo lists only reads (`units.list`), as its read-only gate refuses every write.

**Unit helpers** (agreed change): `GET` and `POST /api/units/conversions` now need the `feeding`
page, and saving needs the `feed` page (or a farm administrator), the same as the
`/api/v1/nutrition/units/conversions` path. Before, the frontend's path ignored page access.
With default page access, vets no longer see the unit list on that path (they have no feeding
page); farm managers and supervisors may now save there (they have the feed page); farm hands
keep the list.

## B8. `cooperative_id` only for cooperatives

`cooperative_id` and `cooperative_name` are now `null` for a single-farm workspace and set only
when `tenant_type` is `"cooperative"`: in the login response and session claims, in
`GET /api/auth/me` (which now has them, read live, together with a live `tenant_type`), in
`GET /api/tenant/profile`, and in the member invite and CSV import responses. Before, every
workspace had `cooperative_id` equal to its `tenant_id`.

What this means for the frontend:

- `normalizeSessionUser` and `normalizeTenantProfile` (`backendApi.js`) refill a missing
  `cooperative_id` from `tenant_id`, so nothing visible changes until those fallbacks go.
- `TenantContext.isCooperative` is `tenant_type === 'cooperative' || Boolean(cooperative_id)`,
  which is true for every user today, so the farm switcher shows for single-farm workspaces.
  **Single-farm workspaces should not see the farm switcher:** decide "cooperative" by
  `tenant_type` alone and drop the `cooperative_id` fallbacks (agreed; the frontend will switch).
- Use `tenant_id` for scoping everywhere (`X-Tenant-ID`, cache keys, the offline store), never
  `cooperative_id`.

## B9. Releasing milk: farm administrators and vets only

`milk.release` (`PUT /api/clinical/cows/<id>/hardlock`, also `/api/clinical/livestock/<id>/hardlock`)
is now allowed for exactly **FARMER, FARM_ADMIN, ADMIN and VETERINARY_DOCTOR**, and the user must
still have the `medical` page. Page access no longer grants it: before, any role whose page access
included `medical` could release.

| Role | Before | After |
|---|---|---|
| FARMER, FARM_ADMIN, ADMIN, VETERINARY_DOCTOR (with `medical`) | allowed | allowed |
| Any of these without the `medical` page | refused | refused |
| FARM_MANAGER, FARM_SUPERVISOR (default pages include `medical`) | allowed | **refused** |
| FARM_HAND, CUSTOMER granted `medical` | allowed | **refused** |

A refusal is `403 FORBIDDEN`, and `capabilities` on `GET /api/auth/me` drops `milk.release`
for these users, so a button gated by `capabilities.includes('milk.release')` follows on its own.
Vets now see the release button; the old FARMER-only role check hid it from them. In a
cooperative, every member FARMER may release milk for any cow in the workspace, as before.

# Phase 1c

Backend requests BR-002, BR-012, BR-033, BR-034, BR-035, and two HR fixes. New codes:
`NAME_REQUIRED`, `NAME_IS_PHONE` (both 400). New reason code: `is_phone`. New capability:
`farm.settings.update`. New endpoints: `GET /api/production/yield/daily`,
`GET` / `PATCH /api/farm/settings`.

## C1. Error envelope: `fields`

The envelope is `{code, error, details?, fields?}`. `fields` (top level) is the one place for
per-field errors on validation failures: request field → reason code, e.g.
`{"full_name": "required"}`. Reason codes sent today: `required`, `invalid`, `too_long`,
`too_large`, `is_phone` (new: word it, e.g. "Enter a name, not a phone number"). Existing `fields`
stay where they were. See [errors.md](errors.md).

## C2. Names are never phone numbers (BR-033)

**Shown names are `null` when a person has no real name** (empty, or a phone number: only digits,
spaces, `+ - ( )`, with 9 or more digits). Never a role label, a username or "Team member": word
the fallback from the role code, in the user's language. This applies to:

| Where | Field |
|---|---|
| `GET /api/auth/me`, login / demo / switch-farm payloads, the token's `name` claim | `name` |
| `GET /api/auth/me` | `staff_profile.full_name` |
| Milk rows (`/api/production/yield`, `/yield/daily` sessions) | `milker_name`, `recorded_by_name` |
| `/yield/daily` rows | `milker_names` (names only; a nameless milker is left out) |
| `GET /api/production/milkers` | `name` |
| Safety board, milk tests | `vet_name`, `updated_by`, `recorded_by_name` |
| HR staff, payroll, payroll run lines, payslips | `name`, `staff_name` (`full_name` stays the stored value the staff form edits) |
| Invitations, receipts (`issuer.name`), staff password reset (`user.name`), cooperative members | `name` |

milker_name null means the milker wasn't recorded; show 'Not recorded'. (Before, a record without
a milker sent the name of the person who entered it; it no longer does: `recorded_by_name` says
who entered it.) No milk or production response carries a phone number, for any role.

**A real name is required where one is set.** Missing: `400 NAME_REQUIRED`,
`fields: {<field>: "required"}`. A phone number: `400 NAME_IS_PHONE`, `fields: {<field>: "is_phone"}`.
`<field>` is the key the request used (`full_name` or `name`):

- `POST /api/auth/register` (also the super admin bootstrap): before, a missing name stored the
  phone number. The register form must now require `full_name` for every sign-up.
- `POST /api/auth/google/signup`: `full_name` / `name`, else Google's name; refused if neither.
- `PATCH /api/auth/me` with `name`: an empty `name` was silently ignored and is now `NAME_REQUIRED`.
- Cooperative admin (`admin_name`) and member invite (`full_name`): a missing name was
  `VALIDATION_ERROR` and is now `NAME_REQUIRED`. CSV import rows: a phone-number name is a row
  error `{row, code: "NAME_IS_PHONE", error}`.
- `POST` / `PATCH /api/hr/staff` `full_name`: a phone number is `NAME_IS_PHONE` (a missing name on
  create is unchanged: `VALIDATION_ERROR`; an empty one on edit still keeps the old name).
- A staff login created from a staff record whose name is a phone number gets no name.

**Existing accounts are not renamed.** `account_flags.name_required: true` (on `/me`, the session
payload and the `PATCH /me` answer) while the account has no real name; ask for one and send
`PATCH /api/auth/me {"name": "..."}`. The flag is false in the answer once it is set.

## C3. `farm_today` (BR-035)

`GET /api/auth/me` and the login, demo and switch-farm payloads send
`"farm_timezone": "Africa/Nairobi", "farm_today": "2026-11-26"` (the login payload had no
`farm_timezone` before). `GET /api/production/yield` and `/yield/daily` send `meta.farm_today`.
It is the farm's day when the response was made: **do not keep it across the farm's midnight.**
Label "Today" from the `meta.farm_today` of the response that carries the rows, or re-read `/me`
(for example when the tab regains focus).

## C4. One row per cow per day, and the farm's milking sessions (BR-034)

**`GET /api/production/yield/daily`**: same query parameters, access (`production` page) and
paging as `GET /api/production/yield`, newest day first, then by tag. `meta` adds `farm_today`.

```json
{
  "items": [{
    "key": "2026-11-25|42", "cow_id": 42, "cow_tag": "SF-009", "cow_name": "Upendo", "day": "2026-11-25",
    "bucket": { "year": "2026", "month": "2026-11", "day": "2026-11-25" },
    "sessions": {
      "Morning": { "id": 9812, "litres": "6.0", "status": "VERIFIED", "timestamp": "2026-11-25T03:10:00+00:00",
                   "milker_id": 7, "milker_name": "Wanjiru Kamau", "recorded_by": 4, "recorded_by_name": "Wanjiru Kamau",
                   "recorded_by_is_milker": true, "recorded_via": "app",
                   "avg_litres": "6.3", "vs_avg_litres": "-0.3", "significant_drop": false, "…": "every milk-list field" },
      "Evening": null
    },
    "total_litres": "6.0", "avg_litres": "12.4", "vs_avg_litres": "-6.4", "significant_drop": false,
    "status": "VERIFIED", "milker_names": ["Wanjiru Kamau"]
  }],
  "meta": { "page": 1, "per_page": 100, "total": 433, "pages": 5, "farm_today": "2026-11-26" },
  "summary": { "…": "as GET /api/production/yield", "session_counts": { "Morning": 431, "Midday": 0, "Evening": 402 } }
}
```

- `sessions`: a key for every session the farm milks (`null` without a record) and for any other
  session with a record that day. **JSON keys carry no order: order the columns by
  `milking_sessions`.** Each entry is the milk-list row (same fields, its record `id` for verify,
  edit and delete) with litre figures as 1-dp strings, and `litres` in place of `amount`.
- Filters: dates and search choose the cow-days; a `session` or `status` filter keeps a cow-day
  when any of its milkings match, and the row still shows the whole day. `summary` counts the
  matching milkings, as on the list.
- `total_litres`: the day's litres. `avg_litres` / `vs_avg_litres`: against the cow's average
  daily total over the 7 days before (days with records), null when there are none.
- `significant_drop`: the milk-drop rule's own verdict, true when it flagged any of the day's
  milkings (no second rule). `status`: the most serious of the day's, ISOLATED > FLAGGED >
  RECORDED > VERIFIED.
- Records saved before duplicates were refused may have two milkings in one session: the session
  shows the latest, `total_litres` counts them all, and `/yield` lists each. Every session entry
  has `record_count` (1 normally, 2 or more for such duplicates), so the row can explain why its
  sessions don't add up to `total_litres`.
- Litre figures here are strings; `/yield` keeps numbers for now (backlog: the same strings there).

**`recorded_by_is_milker`** on each session and on each `/yield` row: `true` only when the
milker on record is known to be the person who entered it (the milker's login is the recorder),
`false` when the milker's login is someone else, `null` when unknown (no milker on record, a
milker without a login, or no recorder).

**Milking sessions.** `GET /api/farm/settings` → `{"farm_id": "farm_3", "milking_sessions": ["Morning", "Evening"]}`
for the session's farm (default Morning and Evening). `PATCH /api/farm/settings`
`{"milking_sessions": [...]}`: sessions from Morning, Midday, Evening, each once, stored in the day's
order (`fields.milking_sessions`: `required` for an empty list, `invalid` otherwise). Needs
`farm.settings.update` (FARMER, FARM_ADMIN, ADMIN; a FARMER only on a single-farm workspace);
others get `403 FORBIDDEN`. Every session payload (`/me`, login, demo, switch farm) sends
`milking_sessions`. Both milk lists send `summary.session_counts` (records per session for the
filters).

## C5. Buyer totals (BR-002, BR-012)

**`GET /api/finance/customers`** adds
`"summary": {"customer_count": 12, "total_outstanding_kes": "18450.00", "settled_count": 7, "unknown_balance_count": 0}`
over the listed customers: outstanding sums positive balances only (a credit never reduces what
others owe); settled is a balance of 0 or less. Read it and delete the sums in `BuyersList.jsx`.

**`GET /api/reports/buyer-performance`** takes several buyers (`buyer_id=1,2,3` or a repeated
`buyer_id`) and combines them on the server:

- `buyers`: `[{id, name, outstanding_balance_kes}]`, always sent. `buyer` is the buyer for one id
  and `null` for several.
- `summary`: the combined totals. Several buyers' `outstanding_balance_kes` sums what each owes
  (credits not subtracted); one buyer's is its own balance, as before.
- `daily_records`: one record per date, the buyers' figures added together.
- Errors: `VALIDATION_ERROR` with `fields.buyer_id` `required`, `invalid`, or `too_large` (more than
  100); an unknown id is `404 NOT_FOUND` with `details.missing_ids`.
- A missing `start_date` or `end_date` leaves that side of the period open (it was a 500).
- **Legacy buyers** (ids found in `buyers`, not `customers`): `outstanding_balance_kes` was the
  sales' full amount, ignoring payments; it is now what the ledger still owes. On the local
  development database two buyers change (production's values: checklist Phase 1c step 3):

  | Tenant | Buyer | Before (KES) | After (KES) |
  |---|---|---|---|
  | 10 | 40 | 129526.80 | 47423.40 |
  | 10 | 41 | 6825.00 | 487.00 |

  Nine other legacy buyers (tenant 1) have no sales: 0 before and after.

Replace the browser's combining in `OperationsReportsPage.jsx` with one call.

## C6. Staff input that was a 500

- `POST /api/hr/staff` with an unreadable `leave_start_date`, `leave_end_date`,
  `expected_return_date` or `actual_return_date` (snake or camel case): `400 VALIDATION_ERROR`
  "`<field>` must be in YYYY-MM-DD format.", `fields: {<field>: "invalid"}`. It was a 500.
- `PATCH /api/hr/staff/<id>` with one of those dates unreadable: the same answer. It was already
  `400 VALIDATION_ERROR` with that message; `fields` is new.
- `POST /api/hr/payroll` with an unreadable `base_salary`: `400 VALIDATION_ERROR`
  "base_salary must be numeric.", `fields: {"base_salary": "invalid"}`.

# Phase 1d

Backend requests BR-036 to BR-040. No new error codes; one new reason (`tenant_mismatch`). New
capabilities: `inventory.item.data_fix`, `inventory.movement.record`, `member_dashboard.view`. New
session fields on sign-in answers (below), `assignable_roles` everywhere, and `status` on the buyer
list.

## D1. Tenant mismatch has a reason (BR-036)

`403 FORBIDDEN "Tenant context mismatch."` now carries `details.reason: "tenant_mismatch"`: an
`X-Tenant-ID` header that is not the session's farm (every route), and a herdsman task body whose
`tenant_id` is another farm. Nothing else in the answer changes.

```json
{ "code": "FORBIDDEN", "error": "Tenant context mismatch.", "details": { "reason": "tenant_mismatch" } }
```

**Can go:** the `/me` re-read after every `403 FORBIDDEN` (`ACCESS_REFUSED_EVENT`). Show "This farm is
no longer available to you" on `details.reason === "tenant_mismatch"`; treat any other `FORBIDDEN`
as a plain refusal.

## D2. One session payload (BR-038)

`GET /api/auth/me` and every answer that starts a session send the same session fields, built by
one function and read live:

`id, name, username, phone_number, email, role, role_label, member_since, staff_profile, is_active,
requires_password_reset, farm_location, tenant_id, tenant_name, tenant_type, cooperative_id,
cooperative_name, farm_id, farm_name, available_farms, permissions, page_access, capabilities,
assignable_roles, session_expires_at, farm_timezone, farm_today, milking_sessions, auth_state,
account_flags, is_demo, read_only, is_platform_admin, mfa_enrolled, mfa_verified`.

Sign-in answers also carry `access_token` and `sub` (and `message` / `phone_verification` where they
did). Changes:

| Answer | Before | After |
|---|---|---|
| `POST /api/auth/login`, `POST /api/auth/demo`, `POST /api/auth/mfa/verify` | no `id`, `email`, `role_label`, `member_since`, `staff_profile`, `is_active`, `permissions`, `capabilities` | the full set |
| `POST /api/auth/switch-farm` | as above, and no `session_expires_at` | the full set |
| Register, Google sign-up, invitation claim, password-reset completion | as above, and no `session_expires_at` | the full set |
| `GET /api/auth/me` | `tenant_name`, `farm_name`, `available_farms` copied from the token | read live (a renamed farm shows at once); `farm_id` is still the session's farm |

`capabilities` in a sign-in answer is decided for the session it starts: the two-factor verify
answer lists what the verified session may do (for the platform admin, `staff.password_reset`).

**Can go:** the `/me` read straight after login, the demo, two-factor and switch-farm
(`AuthContext.signIn`, `TenantContext.switchFarm`). Keep re-reading `/me` when the app regains focus
(capabilities and page access can change while it is open).

## D3. The remaining role checks (BR-037)

| Capability | What | Who (with default pages) |
|---|---|---|
| `inventory.item.data_fix` | "Apply fix" on an inventory item's data warning (`POST /api/inventory/items/<id>/data-fixes`) | FARMER, FARM_ADMIN, ADMIN; anyone granted the `inventory` page |
| `inventory.movement.record` | Record a stock movement, stock count included (`POST /api/inventory/movements`, every movement type) | FARMER, FARM_ADMIN, ADMIN; anyone granted the `inventory` page |
| `member_dashboard.view` | Open `/member/dashboard` (a page of links, no route) | every farm member with at least one page: FARMER, ADMIN, FARM_ADMIN, FARM_MANAGER, FARM_SUPERVISOR, FARM_HAND, VETERINARY_DOCTOR; not CUSTOMER (no pages by default), never the platform admin |

The two inventory capabilities answer exactly as the routes did before (recorded per role and
page case, unchanged). A farm hand gets `inventory.movement.record` only with the `inventory` page:
the frontend's FARMER / FARM_ADMIN / ADMIN rule missed those grants.

**Member dashboard (agreed change):** before, FARMER only (`RoleRoute(['FARMER'])`). Now every
member with pages, so the frontend's default landing for FARM_SUPERVISOR, FARM_HAND and
VETERINARY_DOCTOR (`getDefaultLandingPath` → `/member/dashboard`) now works instead of being
refused by the route guard.

**`assignable_roles`** in every session: the roles this user may give a member they invite, from the
rule the invite and CSV import use (a FARM_ADMIN may not make another FARM_ADMIN); `[]` when the
user may not invite (`members.invite` is not in `capabilities`). For a FARM_ADMIN:
`["FARMER", "FARM_HAND", "FARM_MANAGER", "FARM_SUPERVISOR", "VETERINARY_DOCTOR"]`.

**`page_access` is always a list.** Every session answer already sent it; no session lacks
it. `[]` means no pages (CUSTOMER by default, the platform admin), not "unknown". A stored value the
backend cannot read used to make the session a 500; it now fails closed: `page_access: []` and the
capabilities of a user with no pages.

**Can go:**

- `lib/permissions.js` `canFixInventoryItems` (both uses) → `inventory.item.data_fix` and
  `inventory.movement.record`.
- `lib/staffOnboarding.js` `getAssignableFarmMemberRoles` → `assignable_roles`.
- `RoleRoute`'s role lists for sessions without `page_access`, and the fallbacks in `Sidebar.jsx`
  and `lib/roles.js` (`canAccessCommandCenter`, `canViewAdminControls`, `getDefaultLandingPath`, the
  staff, customers and milk-report links): `page_access` is always there.
- `/member/dashboard`'s `RoleRoute(['FARMER'])` → `member_dashboard.view`.

`tasks.complete` and `staff.password_reset` still have no button (the frontend never calls them).

## D4. Archived buyers (BR-039)

`GET /api/buyers` (also `/api/finance/buyers`) takes `status`: `active` (default, as before),
`archived` or `all`. Same list shape; each buyer has `is_active`; by name. An unknown value is
`400 VALIDATION_ERROR`, `fields: {"status": "invalid"}`. There is no `include_archived` parameter:
send `status=all` or `status=archived`.

Restore: `PATCH /api/buyers/<id>` `{"is_active": true}` (as archiving, with PATCH's permissions). An
archived buyer's name stays taken (`409` on create), so offer "Restore" when a name is in use.

## D5. Buyer performance outstanding (BR-040)

Resolved in Phase 1c (C5): a legacy buyer's `outstanding_balance_kes` is what the ledger still
owes, the same rule as the buyer list's `current_balance`. On the local demo the cooperative (40)
and the hotel (41) read 47423.40 and 487.00 in both. A test pins the agreement.

# Phase 1e

Backend requests BR-041 to BR-043. New error codes: `MEMBER_ROLE_REQUIRED`,
`MEMBER_ROLE_NOT_ASSIGNABLE` ([errors.md](errors.md)). New session fields: `page_keys`,
`page_implies`, `role_page_defaults`. No new capabilities.

## E1. A member or staff login always gets a role the inviter may assign (BR-043)

There is no FARMER default any more: in a cooperative FARMER counts as a farm administrator, so a
blank role created admins. One rule decides everywhere (member invite, CSV import, staff
onboarding): **nobody may assign a role more powerful than their own.**

| Who | `assignable_roles` before | after |
|---|---|---|
| single-farm FARMER, ADMIN | every member role | unchanged |
| FARM_ADMIN | everything but FARM_ADMIN | `["FARM_HAND", "FARM_MANAGER", "FARM_SUPERVISOR", "VETERINARY_DOCTOR"]` (no FARMER) |
| anyone else | `[]` | unchanged |

Staff onboarding (`POST /api/onboarding/invite`, `/provision`, `POST /api/hr/staff/<id>/account-invite`)
used to accept every staff role from anyone holding `staff.onboard`. Now it accepts the staff roles
the user may assign: FARM_HAND, FARM_MANAGER, FARM_SUPERVISOR, VETERINARY_DOCTOR, and FARM_ADMIN
only for a single-farm FARMER or ADMIN. A FARM_ADMIN or a cooperative FARMER can no longer onboard
a FARM_ADMIN.

The errors:

```json
{ "code": "MEMBER_ROLE_REQUIRED", "error": "role is required.", "fields": { "role": "required" } }
{ "code": "MEMBER_ROLE_NOT_ASSIGNABLE", "error": "role must be one of: FARM_HAND, FARM_MANAGER, FARM_SUPERVISOR, VETERINARY_DOCTOR.",
  "details": { "assignable_roles": ["FARM_HAND", "FARM_MANAGER", "FARM_SUPERVISOR", "VETERINARY_DOCTOR"] },
  "fields": { "role": "not_assignable" } }
```

| Request | Before | After |
|---|---|---|
| `POST /api/tenant/members/invite` without `role` | FARMER created | `400 MEMBER_ROLE_REQUIRED`, `fields.role: "required"` |
| Invite with a role the user may not assign | `400 VALIDATION_ERROR "role is not assignable to a tenant member."` | `400 MEMBER_ROLE_NOT_ASSIGNABLE` (above) |
| Staff onboarding without a role, or with one the user may not assign | `400 VALIDATION_ERROR "role must be one of: …"` | `MEMBER_ROLE_REQUIRED` / `MEMBER_ROLE_NOT_ASSIGNABLE` |
| CSV row without a role | FARMER created | row error `MEMBER_ROLE_REQUIRED`, unless `default_role` is sent |
| CSV row with a role the user may not assign | row error without a code | row error `MEMBER_ROLE_NOT_ASSIGNABLE` |
| CSV `default_role` | ignored | fills rows with a blank role; one the user may not assign refuses the whole request: `400 MEMBER_ROLE_NOT_ASSIGNABLE`, `fields.default_role: "not_assignable"`, nothing imported |

**CSV import** (`POST /api/tenant/members/import`, multipart): send `default_role` as a form field
next to `file`; offer it from `assignable_roles`. Every row error now has a code, plus `fields` where
it names a field:

```json
{ "row": 3, "code": "MEMBER_ROLE_REQUIRED", "error": "role is required.", "fields": { "role": "required" } }
```

| Row problem | `code` | `fields` |
|---|---|---|
| name or phone missing | `VALIDATION_ERROR` | `{"full_name": "required"}` and/or `{"phone_number": "required"}` |
| name is a phone number | `NAME_IS_PHONE` (as before, now with `fields`) | `{"full_name": "is_phone"}` |
| phone unreadable | `VALIDATION_ERROR` | `{"phone_number": "invalid"}` |
| role missing / not assignable | `MEMBER_ROLE_REQUIRED` / `MEMBER_ROLE_NOT_ASSIGNABLE` | `{"role": …}` |
| duplicate phone, email or username | `CONFLICT` | — |
| anything else | `INTERNAL_ERROR` | — |

**Can do now:** offer "Default role" on the CSV import again, from `assignable_roles`
(`CooperativeAdminOnboardingPage.jsx`). Mark the row's or the form's role field from `fields`.

## E2. Page defaults, page keys and page implications in the session (BR-041)

Every session body (`GET /api/auth/me` and every answer that starts a session) now carries:

```json
"page_keys": ["dashboard", "production", "tasks", "herd", "breeding", "medical", "feed", "feeding",
              "customers", "finance", "inventory", "reports", "safety", "staff", "payroll", "member_admin"],
"page_implies": { "feed": ["feeding"] },
"role_page_defaults": {
  "FARM_HAND": ["feeding", "herd", "production", "tasks"],
  "FARM_MANAGER": ["breeding", "customers", "dashboard", "feed", "herd", "medical", "production", "reports", "safety", "tasks"],
  "FARM_SUPERVISOR": ["breeding", "feed", "herd", "medical", "production", "reports", "safety", "tasks"],
  "VETERINARY_DOCTOR": ["breeding", "herd", "medical"]
}
```

- `page_keys`: every page key, in display order (the backend's order; the frontend's list had
  `feeding` before `feed`).
- `page_implies`: a granted page includes these pages (`feed` includes `feeding`). Use it in
  `hasPageAccess`.
- `role_page_defaults`: each role this user may give a member (`assignable_roles`) or a staff login
  (`staff.onboard`), with the pages a new login of that role stores when the form sends no
  `page_access`. `{}` when the user may assign no role. The example is a FARM_ADMIN's. A
  single-farm FARMER also gets FARMER and FARM_ADMIN (every page), and a cooperative FARMER (who
  onboards staff but does not invite members) gets the four staff roles above.

A test compares the answer with the backend's constants, so they cannot drift.

**Can go:**

- `lib/staffOnboarding.js`: `DEFAULT_STAFF_PAGE_ACCESS` and `getDefaultStaffPageAccess` →
  `role_page_defaults[role]` (no alias mapping is needed: the keys are the role codes).
- The key list in `STAFF_PAGE_ACCESS_OPTIONS` → `page_keys` (keep the labels from `staffCopy.pages`).
- `lib/roles.js` `PAGE_ACCESS_INCLUDES` → `page_implies`.

## E3. `fields.base_salary` on staff create and edit (BR-042)

`POST /api/hr/staff`, `PATCH /api/hr/staff/<id>` and `POST /api/hr/payroll` read `base_salary` through
one rule. Every `base_salary` error now marks the field, keyed `base_salary` whichever spelling the
request used (as for the leave dates):

| Value | Before (staff create / edit) | After (all three) |
|---|---|---|
| unreadable (`"lots"`, `"NaN"`, `"Infinity"`, a list) | `400 VALIDATION_ERROR "base_salary must be numeric."`, no `fields` | same, `fields: {"base_salary": "invalid"}` |
| negative | `400 VALIDATION_ERROR "base_salary cannot be negative."`, no `fields` (payroll too) | same, `fields: {"base_salary": "invalid"}` |

`"Infinity"` used to pass the staff create and edit check; it is now refused as unreadable.

**Can go:** nothing; `AddEmployeeModal.jsx` and the staff drawer's pay tab already map `base_salary`.
