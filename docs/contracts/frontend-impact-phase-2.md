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
| `status` | `TRIAL`, `ACTIVE`, `GRACE`, `READ_ONLY` (or `EXEMPT`). Computed live on each request: no refresh job, and it changes at farm midnight (Africa/Nairobi). |
| `tier` | `SMALL` (1–10 active cows), `MEDIUM` (11–30), `LARGE` (31+). It only sets the price; every tier has every feature, and there are no plan limits. |
| `active_cows` | The count the tier was set from. |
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
