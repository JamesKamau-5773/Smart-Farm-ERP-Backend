# Backend Phase 4: paying the subscription by M-Pesa, changes the frontend may notice

Codes are listed in [errors.md](errors.md), capabilities in [capabilities.md](capabilities.md). Phase 2
(the `subscription` object, `402 SUBSCRIPTION_READ_ONLY`) is in
[frontend-impact-phase-2.md](frontend-impact-phase-2.md).
The backend decides every amount, tier, status and permission here; the frontend only shows them.
Nothing here is visible until the server sets `SUBSCRIPTION_LAUNCH_DATE` (`subscription: null` until then).

New Kiswahili text below is a draft, marked `// REVIEW`: have a Kiswahili speaker check it.

## P1. Two new fields in the session `subscription` object

```json
{ "status": "ACTIVE", "farm_code": "MS-0012", "last_plan": "MONTHLY", "…": "the Phase 2 fields" }
```

| Field | Meaning |
|---|---|
| `farm_code` | The farm's short code, e.g. `MS-0012`. It is the M-Pesa account reference of its subscription payments, and what support asks for. Show it on the billing screen. `null` for `EXEMPT`. |
| `last_plan` | `MONTHLY` or `YEARLY`: the plan of the farm's last payment, to preselect in the pay form. `null` before the first payment. |

## P2. Who may pay

Show the pay button only when `capabilities` contains `subscription.pay`. It is there for the
farm's administrators (a single-farm `FARMER`, `FARM_ADMIN`, `ADMIN`) when the status is `TRIAL`,
`ACTIVE`, `GRACE` or **`READ_ONLY`** (paying is how a read-only farm becomes writable again). It is
absent while `NOT_STARTED`, for the demo, for the platform admin, and before the launch.

## P3. Start a payment: `POST /api/subscription/payments`

Headers: the session, and **`Idempotency-Key` (required)**: one new key per tap of "Pay". Body:

```json
{ "plan": "MONTHLY", "phone": "0712345678" }
```

* `plan`: `MONTHLY` (one month at the monthly price) or `YEARLY` (twelve months at the yearly price).
  Show `monthly_price_kes` / `yearly_price_kes` from the session; the server charges its own quote.
* `phone` (optional): the M-Pesa number to prompt, any Kenyan mobile form (`07…`, `01…`, `+254…`).
  Leave it out to use the user's verified phone. Prefill it with the user's phone, editable.

`202 Accepted`:

```json
{ "payment": {
    "id": 41, "status": "PENDING", "plan": "MONTHLY", "months": 1, "amount_kes": 1500,
    "tier": "SMALL", "active_cows": 7, "phone": "+254*****678", "account_reference": "MS-0012",
    "result_code": null, "created_at": "2027-02-01T07:15:30Z", "completed_at": null } }
```

The payer now gets the M-Pesa prompt on their phone. Show "Check your phone and enter your M-Pesa
PIN" / "Angalia simu yako na uweke PIN yako ya M-Pesa." // REVIEW, then poll P4.

| Error | When |
|---|---|
| `400 VALIDATION_ERROR`, `fields.plan: "invalid"` | `plan` is not `MONTHLY` or `YEARLY`. |
| `400 VALIDATION_ERROR`, `fields.phone: "required"` | No `phone` and the user has no verified phone. |
| `400 VALIDATION_ERROR`, `fields.phone: "invalid"` | Not a Kenyan mobile number. |
| `422 MPESA_PHONE_REJECTED`, `fields.phone: "not_mpesa"` | M-Pesa cannot prompt this number (e.g. not a Safaricom line). Nothing was charged. |
| `409 SUBSCRIPTION_PAYMENT_PENDING`, `details.payment_id` | A payment for this farm is still waiting on a phone. Poll that payment instead of starting another. |
| `502 MPESA_REQUEST_FAILED` | M-Pesa did not accept the request or could not be reached. Nothing was charged; let the user retry (with a **new** key). |
| `503 MPESA_NOT_CONFIGURED` | Payments are not set up on this server. |
| `403 SUBSCRIPTION_NOT_STARTED` | The farm's trial has not started (the owner has not verified their phone). |
| `403 FORBIDDEN` | No `subscription.pay`. |
| `422 INVALID_IDEMPOTENCY_KEY` | The `Idempotency-Key` header is missing or empty. |
| `429 RATE_LIMITED` | More than 5 attempts in 10 minutes by this user. |

A retry with the **same** key replays the first answer (`Idempotency-Replayed: true`) and never
prompts the phone twice.

## P4. Follow a payment: `GET /api/subscription/payments/<id>`

Same `payment` object. Poll every 5 seconds while `status` is `PENDING`, for up to 2 minutes, then
every 30 seconds (the server asks M-Pesa itself at most every 30 seconds once a payment is 2 minutes
old). Stop on any other status. `404 NOT_FOUND` for another farm's payment.

| `status` | Show | Then |
|---|---|---|
| `PENDING` | "Waiting for M-Pesa…" / "Tunasubiri M-Pesa…" // REVIEW | keep polling |
| `PAID` | "Payment received. Thank you!" / "Malipo yamepokelewa. Asante!" // REVIEW | refresh the session (`GET /api/auth/me`): the new `period_ends_at`, and a read-only farm is writable again |
| `FAILED` | "The payment did not go through. Nothing was charged." / "Malipo hayakufanikiwa. Hakuna pesa iliyokatwa." // REVIEW | offer to retry |
| `EXPIRED` | "We got no answer from M-Pesa. If money left your account, contact support with your farm code." / "Hatukupata jibu kutoka M-Pesa. Kama pesa ilitoka kwenye akaunti yako, wasiliana nasi ukitaja nambari ya shamba lako." // REVIEW | offer to retry |
| `AMOUNT_MISMATCH` | "The amount paid does not match the amount due. Support will settle it; quote your farm code." / "Kiasi kilicholipwa hakilingani na kinachodaiwa. Tutalishughulikia; taja nambari ya shamba lako." // REVIEW | no time was added |

`result_code` is M-Pesa's code for a `FAILED` payment (`1032`: the payer cancelled; `1037`: the
phone could not be reached; `1`: not enough money), or `NO_RESPONSE` when M-Pesa could not be
reached. Optional finer messages:

* `1032`: "You cancelled the payment." / "Umeghairi malipo." // REVIEW
* `1037`: "The phone could not be reached. Check it is on and try again." / "Simu haikupatikana. Hakikisha imewashwa kisha ujaribu tena." // REVIEW
* `1`: "Not enough money in M-Pesa." / "Salio la M-Pesa halitoshi." // REVIEW

## P5. Text for the new codes

| Code | English | Kiswahili |
|---|---|---|
| `SUBSCRIPTION_PAYMENT_PENDING` | A payment is already waiting for an answer on the phone. Check the phone, or try again in a few minutes. | Kuna malipo yanayosubiri jibu kwenye simu. Angalia simu, au jaribu tena baada ya dakika chache. // REVIEW |
| `MPESA_REQUEST_FAILED` | M-Pesa could not start the payment. Nothing was charged; please try again. | M-Pesa haikuweza kuanzisha malipo. Hakuna pesa iliyokatwa; tafadhali jaribu tena. // REVIEW |
| `MPESA_PHONE_REJECTED` | M-Pesa can't send a payment prompt to this number. Use a Safaricom M-Pesa number. | M-Pesa haiwezi kutuma ombi la malipo kwa nambari hii. Tumia nambari ya M-Pesa ya Safaricom. // REVIEW |
| `MPESA_NOT_CONFIGURED` | M-Pesa payments are not available right now. Please try again later. | Malipo ya M-Pesa hayapatikani kwa sasa. Tafadhali jaribu tena baadaye. // REVIEW |

## P6. Not in this phase

* Credit (`credit_balance_kes`) is shown but not yet spent on a payment: every payment charges the full quote.
* Paying straight to the paybill or till from the M-Pesa menu (without the app's prompt) is not
  matched automatically; support records it by hand.
