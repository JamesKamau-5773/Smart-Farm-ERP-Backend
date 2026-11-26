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
