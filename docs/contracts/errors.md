# API error codes

Generated from `app/utils/api_errors.py` by `flask errors docs`. Do not edit by hand: change the
registry and run the command (a test fails while this file is out of date).

Every error response has this shape:

```json
{ "code": "STRING_CODE", "error": "Human-readable English message", "details": { }, "fields": { } }
```

- `code` is always a string from the table below. Codes are a stable contract: the frontend
  translates by code (English and Kiswahili), so a code is never renamed or reused.
- `error` is English text for logs and English-speaking users.
- `details` is optional structured data (for example `details.reason` on `UNAUTHENTICATED`:
  `missing`, `invalid`, `expired` or `revoked`).
- `fields` is optional and the single place for per-field errors on validation failures: it maps
  each request field to a reason code (not a sentence), for example
  `{ "full_name": "required" }`. Reason codes sent today: `required`, `invalid`, `too_long`,
  `too_large`, `is_phone`, `in_future`, `not_found`, `read_only` (a value the server decides, such as a
  buyer's `account_balance`, which changes by an adjustment, see docs/contracts/deliveries.md: leave it out),
  `use_payment_correction` (a balance adjustment's `reason` `payment_entered_wrongly`, no longer accepted: correct the
  payment itself, docs/contracts/deliveries.md); the app also words `too_short` and `too_small`
  for later use. Animal records have more of their own (`before_calving`, `not_dry`,
  `not_before_calving`, `before_last_calving`, `not_milking_and_pregnant`, ...), each listed with its
  field in docs/contracts/animal-status.md. A new health record answers `required` for `cow_id`, `visit_date` and
  `follow_up_status` (the treatment status), and for nothing else. Each row of a bulk delivery has its own reason in `details.rows`
  (docs/contracts/deliveries.md).
- Some older responses also carry other extra top-level fields (`violations`, `can_archive`,
  `demo`, `loan_balance`, `shortages`, `existing_log_id`, `message`, ...). They stay for
  compatibility; any other new field goes in `details`.
- "Status" is the usual HTTP status for the code. "redirect" means the code arrives as
  `?error_code=` on a redirect, not in a JSON body. Reserved codes are documented for later phases
  and are not returned yet.

## General

| Code | Status | When |
|---|---|---|
| `VALIDATION_ERROR` | 400 | The request is missing a field or has an invalid value. |
| `UNAUTHENTICATED` | 401 | No valid session: the token is missing, malformed, expired or revoked (`details.reason`). |
| `FORBIDDEN` | 403 | Signed in, but this account may not do this (`details.reason`: `tenant_mismatch` when the request names another farm than the session's). |
| `NOT_FOUND` | 404 | The resource does not exist, or belongs to another farm. |
| `METHOD_NOT_ALLOWED` | 405 | The path exists but not with this HTTP method. |
| `CONFLICT` | 409 | The change conflicts with existing data (for example a duplicate). |
| `PAYLOAD_TOO_LARGE` | 413 | The upload is larger than the server accepts. |
| `UNSUPPORTED_MEDIA_TYPE` | 415 | The request body has an unsupported content type. |
| `UNPROCESSABLE` | 422 | The request is well-formed but cannot be processed. |
| `RATE_LIMITED` | 429 | Too many requests; honour the Retry-After header. |
| `INTERNAL_ERROR` | 500 | An unexpected server error, logged with the request id. |
| `UPSTREAM_ERROR` | 502 | A service the server depends on failed. |
| `SERVICE_UNAVAILABLE` | 503 | A feature is temporarily unavailable or not configured. |

## Account

| Code | Status | When |
|---|---|---|
| `INVALID_CREDENTIALS` | 401 | Wrong phone/email/username or password. |
| `ACCOUNT_DISABLED` | 403 | The account has been deactivated by the farm. |
| `PASSWORD_RESET_REQUIRED` | 403 | The account must set a new password before doing anything else. |
| `PHONE_VERIFICATION_REQUIRED` | 403 | A Google session must verify a phone number first. |
| `WEAK_PASSWORD` | 400 | The password breaks the password policy (`violations`). |
| `PASSWORD_MISMATCH` | 400 | The new password and its confirmation differ. |
| `INVALID_CURRENT_PASSWORD` | 400 | The current password is wrong. |
| `INVALID_PHONE` | 400 | The phone number cannot be parsed. |
| `PHONE_REQUIRED` | 400 | A phone number is needed for this. |
| `NAME_REQUIRED` | 400 | A person's name is needed (`fields`: the field, `required`). |
| `NAME_IS_PHONE` | 400 | A person's name was given as a phone number (`fields`: the field, `is_phone`). |
| `EMAIL_REQUIRED` | 400 | An email address is needed for this. |
| `PHONE_IN_USE` | 409 | Another account uses this phone number. |
| `EMAIL_IN_USE` | 409 | Another account uses this email address. |
| `DUPLICATE_ACCOUNT` | 409 | The account conflicts with an existing one. |
| `DUPLICATE_FIELD` | 409 | The phone number or email is already used by another account. |
| `PHONE_ALREADY_VERIFIED` | 409 | The phone number is already verified. |
| `EMAIL_ALREADY_VERIFIED` | 409 | The email address is already verified. |
| `RESET_TOKEN_INVALID` | 400 | The password reset link is invalid or expired. |
| `VERIFICATION_TOKEN_INVALID` | 400 | The verification link is invalid or expired. |
| `SIGNUP_SESSION_EXPIRED` | 401 | The Google sign-up session expired; start again. |
| `LAST_LOGIN_METHOD` | 409 | Removing this sign-in method would lock the account out. |
| `CHANNEL_DISABLED` | 400 | This recovery channel (WhatsApp or email) is not available. |
| `FORBIDDEN_TARGET` | 403 | This account cannot act on that user (self, higher rank, super admin or inactive). |
| `MEMBER_ROLE_REQUIRED` | 400 | A member or staff login needs a role; there is no default (`fields`: the field, `required`). Also a CSV row error. |
| `MEMBER_ROLE_NOT_ASSIGNABLE` | 400 | The role is not one this user may assign (`details.assignable_roles`; `fields`: the field, `not_assignable`). Also a CSV row error. |
| `INVALID_FARM` | 400 | The farm id is not one of this account's farms. |
| `BOOTSTRAP_UNAVAILABLE` | 403 | The super admin bootstrap is closed. |
| `INVALID_BOOTSTRAP_KEY` | 403 | The bootstrap key is wrong. |
| `GOOGLE_UNAVAILABLE` | redirect | Google sign-in is not configured (redirect). |
| `GOOGLE_CANCELLED` | redirect | The user cancelled Google sign-in (redirect). |
| `GOOGLE_STATE_MISMATCH` | redirect | The Google response did not match this browser session (redirect). |
| `GOOGLE_EMAIL_UNVERIFIED` | redirect | Google has not verified the email address (redirect). |
| `GOOGLE_ALREADY_LINKED` | 409 | The Google account is linked to another user (also in redirects). |

## Platform admin

| Code | Status | When |
|---|---|---|
| `MFA_REQUIRED` | 403 | The platform admin must complete two-factor authentication first. |
| `MFA_NOT_AVAILABLE` | 403 | Two-factor authentication is only for the platform admin. |
| `MFA_NOT_CONFIGURED` | 503 | The server has no MFA encryption key. |
| `MFA_ALREADY_ENROLLED` | 409 | An authenticator is already set up. |
| `MFA_ENROLLMENT_NOT_STARTED` | 409 | Start enrolment before confirming it. |
| `MFA_NOT_ENROLLED` | 409 | Set up an authenticator first. |
| `MFA_INVALID_CODE` | 401 | The authenticator or recovery code is wrong or already used. |
| `PLATFORM_SCOPE` | 403 | The platform admin account cannot use farm features. |
| `PLATFORM_ADMIN_REQUIRED` | 403 | Only the verified platform admin can do this. |

## Demo

| Code | Status | When |
|---|---|---|
| `DEMO_READ_ONLY` | 403 | The public demo is read-only. |
| `DEMO_FEATURE_UNAVAILABLE` | 403 | Exports, downloads and member admin are off in the demo. |
| `DEMO_UNAVAILABLE` | 503 | The demo farm has not been prepared yet. |

## Requests

| Code | Status | When |
|---|---|---|
| `INVALID_IDEMPOTENCY_KEY` | 422 | The Idempotency-Key header is empty or too long. |
| `IDEMPOTENCY_KEY_REUSED` | 422 | The key was already used with a different request. |
| `IDEMPOTENCY_IN_PROGRESS` | 409 | The first request with this key is still running; retry. |
| `INVALID_PERIOD` | 422 | `period` is not week, month or year. |
| `INVALID_ANCHOR` | 422 | `anchor` is not a YYYY-MM-DD date. |
| `INVALID_LEVELS` | 422 | `levels` is not a list of year, month, week, day. |

## Farm records

| Code | Status | When |
|---|---|---|
| `DUPLICATE_MILK_ENTRY` | 409 | This cow already has a record for that milking date and session, when saving one or moving one there (`existing_log_id`). |
| `CONFIRMATION_REQUIRED` | 409 | Nothing was saved: a delivery, an edit that changes its day or litres, or a bulk batch needs a confirmation first (`details.reasons`: `repeat`, `over_available`; `details.repeat`: the buyers who already have a delivery that day; `details.over_available`: `available_liters`, `day_liters`). Send it again with `confirm_repeat: true` (in a batch, on those rows), or `confirm_over_available: true`. |
| `CALVING_UNDO_BLOCKED` | 409 | Other records depend on this calving, so it cannot be undone (`details.blocked_by`: `calf_has_records`, `calf_left_herd`, `later_breeding`, `later_milk`). |
| `DUPLICATE_INSEMINATION` | 409 | This cow already has an insemination that day with the same bull or straw, when recording one or editing one to match it; send confirm_repeat: true for a genuine second service (`details`: `existing_id`, `date`). |
| `COW_DRY_ON_DATE` | 400 | The cow was dry on the milking date (`details`: `cow_id`, `milking_date`, `dry_date`, null when not recorded). |
| `COW_NOT_LACTATING` | 409 | Confirming that a cow is dried, or still milked, is only for a cow in the herd whose milking status is Lactating (`details`: `cow_id`, `milking_status`). |
| `MILK_AFTER_DRY_DATE` | 409 | Milk is recorded on or after the dry date, so she was not dried then (`details`: `cow_id`, `dry_date`, `milk_dates`). |
| `LEDGER_FARM_REQUIRED` | 422 | Nothing was saved: every money entry (a delivery, payment, cost, income or adjustment) belongs to one of the account's farms, and none could be decided (`details.reason`: `no_farm`: the account has no active farm; `several_farms`: it has more than one and the session names none, so sign in to one; `other_farm`: the farm named is not this account's). |
| `WITHDRAWAL_ACTIVE` | 409 | The cow is in a milk withdrawal period; send override_reason to release it. |
| `INSUFFICIENT_STOCK` | 400 | Not enough stock for the batch (`shortages`). |
| `STOCK_CHANGE_REQUIRES_MOVEMENT` | 400 | Stock changes only through restock, use or stock count. |
| `ITEM_IN_USE` | 409 | The inventory item has history; archive it instead. |
| `CUSTOMER_HAS_HISTORY` | 409 | The customer has deliveries, payments or adjustments; archive instead (`can_archive`; `POST /api/finance/customers/<id>/archive`). Checked before `CUSTOMER_HAS_BALANCE`, so a buyer with history gets this code whatever the balance. |
| `CUSTOMER_HAS_BALANCE` | 409 | The customer still has a balance; settle it first. |
| `CUSTOMER_ARCHIVE_CONFIRM_BALANCE` | 409 | Nothing was saved: the buyer still has a balance (`details.balance`, KES; above 0 the buyer owes the farm). Archiving keeps it on record, and in `total_outstanding_kes` of the Buyer List (also `archived_outstanding_kes`); send the archive again with `confirm_balance_kept: true`. |
| `STATEMENT_LINK_INVALID` | 404 | Shared statement links are disabled. |
| `ATTACHMENT_LIMIT` | 409 | The ledger entry already has the maximum number of attachments. |

## Staff

| Code | Status | When |
|---|---|---|
| `HAS_HISTORY` | 409 | The employee has records; offboard instead of deleting. |
| `LOAN_OUTSTANDING` | 409 | The employee still owes advances (`loan_balance`). |
| `EMPLOYEE_OFFBOARDED` | 409 | The employee has left. |
| `ALREADY_OFFBOARDED` | 409 | The employee was already offboarded. |
| `BALANCE_CHANGE_REQUIRES_ADVANCE` | 400 | Advance balances change only through advances and repayments. |
| `PAYROLL_NOT_FINALIZED` | 409 | Payslips exist once the payroll run is finalized. |

## Files

| Code | Status | When |
|---|---|---|
| `STORAGE_UNAVAILABLE` | 502 | File storage (Cloudinary) failed; nothing was saved. |
| `STORAGE_NOT_CONFIGURED` | 503 | Uploads are refused: production has no Cloudinary configuration. |
| `FILE_NOT_AVAILABLE` | 404 | The stored file is missing or not this farm's; show a placeholder. |

## Subscription

| Code | Status | When |
|---|---|---|
| `SUBSCRIPTION_READ_ONLY` | 402 | The trial or paid period and its grace have ended: the farm can sign in, view and export, and change only its own profile and password (`details`: `status`, `read_only_since`). Every role, staff included. |
| `SUBSCRIPTION_NOT_STARTED` | 403 | The farm's trial has not started: it starts when the owner verifies their phone. Until then the farm can sign in and view, and change only its own profile, password and phone (`details`: `status`). Every role, staff included; never the demo. |
| `SUBSCRIPTION_GRACE` | — | **Reserved, not returned yet.** Informational: the period has ended and the farm is in its grace period (not an error status). |
| `MPESA_NOT_CONFIGURED` | 503 | M-Pesa payments are not configured on this server. |
| `SUBSCRIPTION_PAYMENT_PENDING` | 409 | A payment for this farm is already waiting for the payer's answer on their phone (`details`: `payment_id`). Wait for it, or retry after it ends. |
| `MPESA_REQUEST_FAILED` | 502 | M-Pesa did not accept the payment request, or could not be reached. Nothing was charged; try again. |
| `MPESA_PHONE_REJECTED` | 422 | M-Pesa cannot send a payment prompt to this number (for example, it is not a Safaricom line). Nothing was charged; use another M-Pesa number (`fields`: `phone`). |
| `MANUAL_PAYMENT_NOT_CONFIGURED` | 503 | Paying by M-Pesa outside the app is not set up on this server: no number to pay to. |
| `PAYMENT_CLAIM_PENDING` | 409 | This farm already has an M-Pesa payment waiting to be confirmed (`details`: `claim_id`). Wait for it to be confirmed or rejected. |
| `PAYMENT_CLAIM_DUPLICATE_CODE` | 409 | This M-Pesa code is already recorded or waiting to be confirmed (`fields`: `mpesa_code`). |
| `PAYMENT_CLAIM_BELOW_QUOTE` | 422 | The amount is less than the price of the plan (`details`: `quoted_amount_kes`; `fields`: `amount_kes`). |
| `PAYMENT_CLAIM_ALREADY_DECIDED` | 409 | This payment was already confirmed or rejected (`details`: `status`). |
