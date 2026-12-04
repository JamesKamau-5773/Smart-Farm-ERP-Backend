# Backend Phase 2: subscriptions, changes the frontend may notice

Codes are listed in [errors.md](errors.md), capabilities in [capabilities.md](capabilities.md).
The backend decides every date, status, price and permission here; the frontend only shows them.

**Until the server sets `SUBSCRIPTION_LAUNCH_DATE`, the only change is a new `subscription: null`
key in the session payload.** Nothing is gated and no status is shown. The launch date is set only
once automatic payments are live (Phase 4), so build the screens now and expect them to stay hidden.

## S1. `subscription` in the session payload

`GET /api/auth/me` and every answer that starts a session (login, demo, two-factor verify, switch
farm, register, Google sign-up, invitation claim, password reset) carry one `subscription` object.
The farm (tenant) is billed, so every member of a farm sees the same object.

| Value | When |
|---|---|
| `null` | Subscriptions have not started (no launch date, or before that farm day). Show nothing. |
| `{"status": "EXEMPT", …every other field null}` | The public demo and the platform admin. Never billed or gated. |
| the object below | Every other farm. |

```json
{
  "status": "TRIAL",
  "tier": "MEDIUM",
  "active_cows": 11,
  "trial_ends_at": "2027-03-01T20:59:59Z",
  "period_ends_at": "2027-03-01T20:59:59Z",
  "grace_ends_at": "2027-03-04T20:59:59Z",
  "read_only_since": null,
  "days_left": 51,
  "is_founding": true,
  "price_lock_until": null,
  "monthly_price_kes": 2500,
  "yearly_price_kes": 25000,
  "credit_balance_kes": 0
}
```

| Field | Meaning |
|---|---|
| `status` | `TRIAL`, `ACTIVE`, `GRACE`, `READ_ONLY`, `NOT_STARTED` (Phase 2b, below) (or `EXEMPT`). Computed live on each request: no refresh job, and it changes at farm midnight (Africa/Nairobi). |
| `tier` | `SMALL` (1–10 active cows), `MEDIUM` (11–30), `LARGE` (31+). It only sets the price; every tier has every feature, and there are no plan limits. |
| `active_cows` | The count the tier was set from: the farm's animals on the herd register, calves included. Sold, dead and archived animals never count (BR-046). |
| `trial_ends_at` | The end of the trial (23:59:59 farm time on its last day, as UTC). `null` when the farm got no trial (the owner's phone already had one). |
| `period_ends_at` | When the current covered period ends (trial, paid or free days). After it the farm is in `GRACE`. `null` only when nothing was ever covered. |
| `grace_ends_at` | The end of the 3-day grace after `period_ends_at`. Writes still work during grace. |
| `read_only_since` | When `READ_ONLY` began (00:00 farm time, as UTC). `null` unless the status is `READ_ONLY`. |
| `days_left` | Farm days left, today included: until `period_ends_at` in `TRIAL` and `ACTIVE`, until `grace_ends_at` in `GRACE`. `0` in `READ_ONLY`. Use it as it is; don't compute it from the timestamps. |
| `is_founding` | One of the first 100 farms (created before launch, or within 60 days after it): a 60-day trial and the launch price for 12 months. |
| `price_lock_until` | The end of a founding farm's launch price, which starts with its first paid period. `null` until then, and always `null` for other farms. |
| `monthly_price_kes`, `yearly_price_kes` | What this farm would pay today (whole KES), with its lock applied. |
| `credit_balance_kes` | Money paid beyond what was quoted, less refunds. |

All instants are UTC ISO strings ending in `Z`. Show them in Africa/Nairobi time.

## S2. `402 SUBSCRIPTION_READ_ONLY`

While the status is `READ_ONLY`, every write (POST, PUT, PATCH, DELETE) is refused for every role,
staff included:

```json
{ "code": "SUBSCRIPTION_READ_ONLY",
  "error": "The subscription has ended: this farm can view and export its records but not change them.",
  "details": { "status": "READ_ONLY", "read_only_since": "2027-03-04T21:00:00Z" } }
```

These still work: sign-in, sign-out, two-factor authentication, password recovery, switching farm,
every GET (exports included), and the user's own profile, name, password, phone and email
verification and Google link (`PATCH /api/auth/me`, `POST /api/auth/password`, …).

**Offline queue:** the refusal happens before idempotency, so a refused write does **not** use up
its `Idempotency-Key`. Keep a queued write (and its key) on a 402 and retry it after the farm
renews: it will then succeed once. Don't drop it, and don't retry it in a loop while the farm is
read-only.

Add English and Kiswahili text for the code. `SUBSCRIPTION_GRACE` and `MPESA_NOT_CONFIGURED`
stay reserved and are not returned. `GRACE` exists only as a `status`, not as an error.

## S3. Capabilities

- While `READ_ONLY`, every write action is missing from `capabilities`, so buttons gated by
  capability hide themselves. Read-only actions (`units.list`, `member_dashboard.view`) stay.
- New `subscription.pay`: a single-farm FARMER, FARM_ADMIN or ADMIN, only once subscriptions have
  started and never for the demo or the platform admin. It stays present while `READ_ONLY`,
  because paying is what ends it. Use it to decide who sees "Renew". **There is no payment route
  yet** (automatic M-Pesa payments are Phase 4). Until then payments are recorded by the platform
  admin, so "Renew" can only tell the user how to pay and whom to contact.

## S4. WhatsApp bot

On a `READ_ONLY` farm the bot answers milk logging (and the confirm step of an entry started
earlier) with a short renew message, in English and then Kiswahili. The menu and herd view still
work. Nothing to change in the app.

## Not in Phase 2

Payment from the app, reminders (days 7, 3 and 1, in-app and email), price-change notices, and an
admin screen for subscriptions come in later phases.

# Phase 2b

## B1. The trial starts when the owner's phone is verified

No sign-up writes a trial any more. A farm created on or after the launch day starts its trial on
the farm day its owner (the account that signed up) verifies their phone by WhatsApp, through the
existing flow (`POST /api/auth/phone/verification`, then the `VERIFY-…` message). Farms created
before the launch keep the trial from the launch day. Nothing changes before
`SUBSCRIPTION_LAUNCH_DATE` is set (`subscription: null`).

**Sign-up screens: no change.** Register and Google sign-up return the same bodies as before.
Google sign-up still returns `auth_state: PHONE_VERIFICATION_REQUIRED` and its `phone_verification`
object; password sign-up still returns `auth_state: ACTIVE`.

What the frontend sees until the owner verifies (only once subscriptions have started):

- `subscription.status` is the new value **`NOT_STARTED`**. `trial_ends_at`, `period_ends_at`,
  `grace_ends_at`, `read_only_since` and `days_left` are `null`; `tier`, prices and `is_founding`
  are filled in.
- Every write is refused with **`403 SUBSCRIPTION_NOT_STARTED`**, for every role, staff included
  (the same allowlist as `SUBSCRIPTION_READ_ONLY`: sign-in, profile, password, phone and email
  verification still work):
  ```json
  { "code": "SUBSCRIPTION_NOT_STARTED",
    "error": "This farm's trial starts when the owner verifies their phone number; until then records cannot be changed.",
    "details": { "status": "NOT_STARTED" } }
  ```
  Like `402`, it is refused before idempotency: keep a queued write and its key.
- Write actions are missing from `capabilities`, as in `READ_ONLY`.
- The WhatsApp bot answers farm writes with "the trial starts when the owner verifies their phone",
  in English and Kiswahili.

To do in the app: English and Kiswahili text for `SUBSCRIPTION_NOT_STARTED`, and a `NOT_STARTED`
state in the subscription banner that sends the owner to verify their phone (the existing
`/verify-phone` screen; `account_flags.phone_verified` is `false`). A password owner is not gated
by `auth_state`, so this banner is how they learn to verify.

Once verified, the status is `TRIAL` (30 days from that day; 60 for a founding farm), or
`READ_ONLY` straight away when that phone already had a trial on another farm (Phase 2 rule).

## B2. The demo never asks for a phone

A demo session is never refused with `PHONE_VERIFICATION_REQUIRED` or `SUBSCRIPTION_NOT_STARTED`
(its subscription is `EXEMPT`), and its `auth_state` is `ACTIVE`. Its `account_flags` now say
`needs_phone: false` and `phone_verified: null` (the demo account has no phone, and the question
does not apply). Before, `needs_phone` was `true`.

**Frontend fix needed:** `getPhonePrompt` (`src/lib/authState.js`) returns `'add'` when
`!user.phone_number`, whatever the flags say, so `PhoneVerificationBanner` (in `DashboardLayout`)
still shows "add your phone" on the demo, whose `phone_number` is `null`. Skip the prompt when
`is_demo` is true, or rely on `needs_phone` alone.

## B3. `assignable_staff_roles` in the session (BR-044)

`GET /api/auth/me` and every answer that starts a session now send `assignable_staff_roles`: the
roles this user may give a staff member's login (staff onboarding, staff invites), sorted. `[]` when
the user may not onboard staff (no `staff.onboard`). The backend checks the same list at those
routes and refuses any other role with `400 MEMBER_ROLE_NOT_ASSIGNABLE`.

| Who | `assignable_staff_roles` |
|---|---|
| Single-farm FARMER, ADMIN | `FARM_ADMIN`, `FARM_HAND`, `FARM_MANAGER`, `FARM_SUPERVISOR`, `VETERINARY_DOCTOR` |
| FARM_ADMIN | `FARM_HAND`, `FARM_MANAGER`, `FARM_SUPERVISOR`, `VETERINARY_DOCTOR` |
| Cooperative member FARMER (onboards staff, cannot invite members) | `FARM_HAND`, `FARM_MANAGER`, `FARM_SUPERVISOR`, `VETERINARY_DOCTOR` |
| Anyone without `staff.onboard` | `[]` |

**Can do now:** offer the staff login role choices from `assignable_staff_roles` and drop the
`role_page_defaults`-minus-FARMER rule (marked `TODO(BR-044)`). The values are the same as that
rule gives today, so nothing on screen changes. Keep using `role_page_defaults` for each role's
default pages.
