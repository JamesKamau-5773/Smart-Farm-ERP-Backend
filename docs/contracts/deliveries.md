# Milk deliveries

A delivery is logged one at a time (`POST /api/finance/deliveries`) or several together (`.../batch`). Once
saved they are the same: either kind is listed, edited and deleted with the single routes. Both need the same
permission, the finance page, and both ask the same questions before saving (see
[409 `CONFIRMATION_REQUIRED`](#409-confirmation_required-something-to-ask)).

## One delivery

### The form

`GET /api/finance/deliveries/form?customer_id=11&date=YYYY-MM-DD`

    {"date": "2026-12-17", "available_liters": 24.0, "delivered_liters": 2.0,
     "buyer": {"customer_id": 11, "name": "Mama Cira", "usual_liters": 2.0,
               "already_delivered": [{"id": 3838, "liters": 2.0}]}}

The fields mean the same as in the bulk form below; `buyer` is that buyer's entry there. An empty
`already_delivered` means no delivery exists that day. When editing, the delivery being edited is in it too.
Archived buyers and future days are answered. The single route accepts a future day; since 2026-12-23 it refuses a new
delivery to an archived buyer (400, `fields.customer_id = inactive`), so do not offer saving for one.

400 `VALIDATION_ERROR`: `fields.date` (`required`, `invalid`), `fields.customer_id` (`required`, `invalid`,
`not_found` for a number too large to be an id). 404 `NOT_FOUND`: not one of the farm's buyers.

### The price before saving

`GET /api/finance/deliveries/preview?customer_id=11&date=YYYY-MM-DD&liters_delivered=2.5&personal_consumption_liters=0`

    {"customer_id": 11, "date": "2026-12-17", "liters_delivered": 2.5, "personal_consumption_liters": 0.0,
     "billable_liters": 2.5, "price_per_liter": 60.0, "amount": 150.0,
     "current_balance": 100.0, "new_balance": 250.0}

Worked out by the same calculation as the save, for a new delivery; nothing is saved. The parameters have the names of
the `POST` fields; `personal_consumption_liters` may be left out (0). The rate is the buyer's rate now, whatever the
`date`, as when saving. `new_balance` holds as long as nothing else is saved for the buyer in between. An edit is not
previewed: it keeps the rate the delivery was saved with. The preview does not ask the questions of the save
(409 `CONFIRMATION_REQUIRED`). Same permission as saving.

400 `VALIDATION_ERROR`, in `fields`: `customer_id` (`required`, `invalid`, `not_found`), `date` (`required`, `invalid`),
`liters_delivered` (the reasons of `liters` in the [bulk table](#400-validation_error-something-to-correct)),
`personal_consumption_liters` (`invalid`: not a number or below 0, `too_large`: more than the litres delivered,
`too_many_decimals`). 404 `NOT_FOUND`: not one of the farm's buyers.

### Saving and editing

`POST /api/finance/deliveries`. The two confirmations are optional:

    {"customer_id": 11, "date": "2026-12-17", "liters_delivered": 2, "personal_consumption_liters": 0,
     "notes": "", "confirm_repeat": false, "confirm_over_available": false}

A buyer whose rate is 0, such as "Home", is accepted as in a batch: the amount is 0 and all the litres are saved as
`personal_consumption_liters`, whatever was sent there. It used to answer 400.

`PATCH /api/finance/deliveries/<id>` takes the same fields except `customer_id`, which is ignored: an edit
cannot move a delivery to another buyer. It asks only when the day or the litres really change, and then it
asks both questions again, also when they were confirmed before. The delivery being edited is not counted as
a repeat of itself, and `day_liters` has its new litres instead of its old ones.

Every delivery's ledger entry (and every other new ledger entry, since 2026-12-23) belongs to a farm: the session's,
else the account's only active farm. When neither decides it, nothing is saved: 422 `LEDGER_FARM_REQUIRED`,
`details.reason` `no_farm` (the account has no active farm), `several_farms` (sign in to one) or `other_farm`. This is the
same for the bulk form, an edit and a delete. Entries saved without a farm before then are listed, and put right, by
`scripts/repair_ledger_farms.py` (dry run by default).

### The answer

`POST` (201), `PATCH` (200) and each item of `GET /api/finance/deliveries?customer_id=11`:

    {"id": 3846, "date": "2026-12-17", "liters_delivered": 3.5, "personal_consumption_liters": 0.0,
     "billable_liters": 3.5, "price_per_liter": 60.0, "total_price": 210.0, "amount": 210.0, "notes": ""}

`amount` is what the buyer owes for the delivery, always a number (0 when nothing is billed). `total_price`
is the same figure under its older name.

## The bulk form

`GET /api/finance/deliveries/batch?date=YYYY-MM-DD`

    {"date": "2026-12-17", "available_liters": 24.0, "delivered_liters": 2.0,
     "buyers": [{"customer_id": 11, "name": "Mama Cira", "usual_liters": 2.0,
                 "already_delivered": [{"id": 3838, "liters": 2.0}]}]}

* `buyers`: every active buyer, by name.
* `usual_liters`: the buyer's contract litres, null when 0 or not set.
* `already_delivered`: that day's deliveries to the buyer, however they were logged.
* `available_liters`: the milk the farm can deliver that day: saleable milk, less calf feeding and bulk buyer
  sales. Null when no milk is recorded for the day. 0 means milk was recorded and none of it can be delivered.
* `delivered_liters`: how much of it is already delivered.

`date` is required. 400 `VALIDATION_ERROR`, `fields.date`: `required`, `invalid`, `in_future`.

## Saving

`POST /api/finance/deliveries/batch`, with an optional `Idempotency-Key`:

    {"delivery_date": "2026-12-17", "confirm_over_available": false,
     "rows": [{"customer_id": 11, "liters": 2, "confirm_repeat": false}]}

201. Everything is saved, or nothing is:

    {"delivery_date": "2026-12-17",
     "deliveries": [{"id": 3846, "customer_id": 11, "name": "Mama Cira", "liters": 2.0, "amount": 120.0,
                     "new_balance": 6000.0}],
     "totals": {"deliveries": 1, "liters": 2.0, "amount": 120.0}}

A buyer whose rate is 0, such as "Home", has an amount of 0. All its litres are saved as
`personal_consumption_liters`, as "Home" already is. To change such a delivery later, send both
`liters_delivered` and `personal_consumption_liters`.

### 400 `VALIDATION_ERROR`: something to correct

`details.rows` lists every bad row, `fields` the problems outside the rows (left out when there are none):

    {"code": "VALIDATION_ERROR", "error": "...", "fields": {"delivery_date": "in_future"},
     "details": {"rows": [{"customer_id": 13, "field": "liters", "reason": "must_be_positive"}]}}

| `field` | `reason` |
| --- | --- |
| `liters` | `required`, `invalid` (not a number), `must_be_positive` (0 or less), `too_large`, `too_many_decimals` (more than 2), `amount_not_exact` (litres times the rate is not a whole number of cents) |
| `customer_id` | `required`, `invalid`, `not_found` (another farm's buyer included), `inactive`, `duplicate` (listed twice) |
| `row` | `invalid` (not an object) |

`fields.delivery_date`: `required`, `invalid`, `in_future` (Nairobi time). `fields.rows`: `required`, `invalid`.

### 409 `CONFIRMATION_REQUIRED`: something to ask

The same for a single delivery, an edit and a batch. Every reason comes in one answer; for a single delivery
`repeat` has at most one entry:

    {"code": "CONFIRMATION_REQUIRED", "error": "...", "details": {
      "reasons": ["repeat", "over_available"],
      "repeat": [{"customer_id": 11, "name": "Mama Cira", "already_liters": 2.0,
                  "already_delivered": [{"id": 3838, "liters": 2.0}]}],
      "over_available": {"available_liters": 24.0, "day_liters": 26.5}}}

* `repeat`: these buyers already have a delivery that day. Accepted with `confirm_repeat: true`, in a batch on each row.
* `over_available`: the day's deliveries, the ones being saved included (`day_liters`), would be more than the milk
  available. Accepted with `confirm_over_available: true`. Never asked when the available milk is null.

A reason that does not apply is `[]` or null. Only a JSON `true` confirms. Nothing was saved, so the same
`Idempotency-Key` can be used for the corrected or confirmed request. Once a delivery or a batch is saved,
sending it again with its key returns the saved answer (`Idempotency-Replayed: true`).

## The buyer

`POST /api/finance/customers`, `PATCH /api/finance/customers/<id>`, and every answer with a buyer:

    {"id": 11, "name": "Mama Cira", "phone_number": "0712000101", "contact_person": "Wanjiku Kamau",
     "email": "kiosk@example.com", "address": "Stall 4, Limuru market", "customer_type": "cooperative",
     "daily_contract_liters": 2.0, "agreed_rate_per_liter": 60.0, "account_balance": 100.0, "is_active": true,
     "archive_change": {"action": "archived", "at": "2026-12-23T09:15:02.118000+00:00", "by_user_id": 4,
                        "by_name": "James Kamau"}}

`archive_change` (since 2026-12-23): who archived or restored the buyer last, and when, from the audit trail. `action` is
`archived` or `restored`; `at` is an ISO time with its offset; `by_name` is null when the person has no real name on record
(word it from nothing then, e.g. "a team member"). Null when the buyer was never archived, or was archived before this was
recorded.

`contact_person`, `email`, `address` and `customer_type` (the buyer type, any text) are optional. Null when not given, also
on every buyer saved before they existed: show that as not recorded, not as "individual". Blank or null clears one; one
that is left out of a `PATCH` is kept. 400 `VALIDATION_ERROR`, in `fields`: `too_long` (over 120, 120, 255 and 50 characters),
`invalid` (not text, or an `email` that is not an address).

### The list, and what the signed-in user may do

`GET /api/finance/customers?status=active` (the default), `archived` or `all`: the buyers by name. Archived buyers are left
out unless asked for. 400 `VALIDATION_ERROR`, `fields.status = invalid`, for any other value. `summary`:

    {"customer_count": 3, "total_outstanding_kes": "600.00", "archived_outstanding_kes": "500.00",
     "settled_count": 1, "unknown_balance_count": 0}

`customer_count`, `settled_count` and `unknown_balance_count` count the buyers listed. `total_outstanding_kes` is what every
buyer of the farm owes, archived ones included, whatever `status` (since 2026-12-23; before, only the buyers listed), so
archiving a buyer never changes it. `archived_outstanding_kes` is the part owed by archived buyers, to show next to it
("of which KES 500 by archived buyers"). Both are text with cents; a credit is never subtracted from what the others owe;
null only when a balance is missing. The ledger's `outstanding_receivables` and the dairy unit economics report's
receivables include archived buyers too.

The list's answer carries `permissions` next to `summary` (since 2026-12-23, BR-067); the buyer itself does not, so every
answer with a buyer keeps the shape above:

    "permissions": {"can_adjust_balance": true, "can_correct_payments": true, "can_archive": true}

* `can_adjust_balance`: the balance adjustment and its preview (capability `customers.balance.adjust`).
* `can_correct_payments`: correcting or cancelling a payment, and every other ledger correction (`ledger.correct`).
* `can_archive`: archiving and restoring a buyer (`customers.archive`).

Each is decided as the route decides it, by the same rule as `GET /api/auth/me` `capabilities`: show or hide the button by
it, never by role. False in the read-only demo and on a read-only subscription. A record can still refuse (for example a
payment already corrected).

### Archiving a buyer

`POST /api/finance/customers/<id>/archive`, `{}` or `{"confirm_balance_kept": true}`. `POST .../restore`, no body. Both
answer 200 with the buyer (`is_active` false or true, and `archive_change`). Each change is recorded in the audit trail
with who and when (`CUSTOMER_ARCHIVED`, `CUSTOMER_RESTORED`); archiving an archived buyer, or restoring an active one,
changes and records nothing.

An archived buyer is left out of the Buyers list, the delivery forms and the report's count of buyers, and a new delivery to
them is refused: 400 `VALIDATION_ERROR`, `fields.customer_id = inactive` (the single route, its preview, and per row in the bulk
route). Nothing is deleted: deliveries, payments, adjustments, receipts and the balance stay, the buyer still opens by id and
in the ledger and statement, and payments and corrections are still taken, so a buyer who owes can settle. Restoring lists
the buyer again and lets them take deliveries.

A buyer whose balance is not 0 is archived only with `"confirm_balance_kept": true` (a JSON true). Without it: 409
`CUSTOMER_ARCHIVE_CONFIRM_BALANCE`, `details.balance` (KES; above 0 the buyer owes the farm), and nothing changes. Ask
"Mama Cira still owes KES 500. The balance stays on record. Archive?" and send it again with the confirmation. The same rule
holds for `PATCH /api/finance/customers/<id>` with `is_active: false` (send `confirm_balance_kept` in the same body).

404 `NOT_FOUND`: not one of the farm's buyers. Who may: `customers.archive`: the farm owner, farm admins, and staff who have
the `customers` page (a farm manager has it unless it was taken away), as for `PATCH` and `DELETE` of a buyer. A buyer with
history cannot be deleted (`CUSTOMER_HAS_HISTORY`, `can_archive: true`): archive them instead.

### The balance

`account_balance` cannot be set by `POST` or `PATCH`. A value that differs from the balance the buyer has (0 for a new one)
answers 400, `fields.account_balance = read_only`, and nothing of the request is saved. The same value, null or an empty
text sets nothing and is let through, because the app's form still sends its balance box with every save. Leave it out.

A balance changes only through deliveries (saving, editing, deleting), payments
(`POST /api/finance/customers/<id>/payments`) and the adjustments below.

### Correcting the balance, and an opening balance

`POST /api/finance/customers/<id>/adjustments`, with an optional `Idempotency-Key`:

    {"amount": 1500, "date": "2026-12-20", "reason": "opening_balance", "note": "From the old book"}

* `amount`: what the buyer owes more; negative when the buyer owes less. It is the change, not the new balance.
  Or, since 2026-12-23, `amount` above 0 with `direction`: `more` or `less` (any other value: `fields.direction = invalid`;
  a negative `amount` with it: `fields.amount = must_be_positive`).
* `date`: the day it counts from, today or earlier (Nairobi time).
* `reason`: `opening_balance` or `other`. `payment_entered_wrongly` is no longer accepted (since 2026-12-23): a payment
  entered wrongly is corrected on the payment itself (below), so its income is put right too. It answers 400,
  `fields.reason = use_payment_correction`. Adjustments saved with it before still read as before.
* `note`: at most 255 characters. Required with `other`, optional with the others.

A new buyer's starting debt is entered the same way after the buyer is created, with `opening_balance`.

201: `{"customer": <the buyer, with the new balance>, "transaction": <the ledger entry>}`, as for a payment. The entry is a
`Debit` (up) or a `Credit` (down) with a positive `amount`, `category` "Opening Balance" or "Other", and:

    "adjustment": {"reason": "other", "note": "Typed 250", "amount": -50.25,
                   "recorded_by": {"id": 7, "name": "Wanjiku Kamau"}}

`adjustment` is on every ledger entry (`GET /api/finance/ledger`), null when it is not an adjustment. Its `amount` has the
sign; `recorded_by.name` is null when that person has no name saved.

The buyer statement (`GET /api/reports/buyer-statement`) lists each adjustment with its reason, note and who made it. Only a
statement with at least one has the column `adjusted` and the figure `total_adjusted`.

An adjustment is never edited or deleted: a wrong one is corrected with another one. It is not income, a payment or a cost.

400 `VALIDATION_ERROR`, every wrong field at once in `fields`, and nothing is saved: `amount` (`required`, `invalid`: not a
number, or 0, `too_large`: also when the new balance would be, `too_many_decimals`), `date` (`required`, `invalid`,
`in_future`), `reason` (`required`, `invalid`, `use_payment_correction`), `note` (`required`, `invalid`, `too_long`). 404 `NOT_FOUND`: not one of the
farm's buyers.

Allowed for exactly the people who may record a payment from a buyer: the farm owner and farm admins, and staff who have
the `customers` page (a farm manager has it unless it was taken away). Capability `customers.balance.adjust`; on the buyer
answers, `permissions.can_adjust_balance`.

**Before saving:** `GET /api/finance/customers/<id>/adjustments/preview?amount=50&direction=less` (or `amount=-50`), the
same `amount` and `direction` as the save, by the same rule; it saves nothing:

    {"customer_id": 11, "amount": -50.0, "direction": "less", "current_balance": 500.0, "new_balance": 450.0}

400 `VALIDATION_ERROR` for `amount` and `direction` as above (`too_large` also when the new balance would be); 404
`NOT_FOUND`; 403 for whoever may not save it. Show `new_balance` as it comes: do not work it out.

### A payment entered wrongly

A posted payment from a buyer (`transaction_type` `Payment`, `customer_id` set) is corrected or cancelled; it is never edited
or deleted. Permission `ledger.correct`, as for every ledger correction: the farm owner, farm admins (and roles that
inherit the owner's), and staff the owner gave the `finance` page; not in the read-only demo or a read-only subscription.

**Correct** (wrong amount, day or reference): `POST /api/finance/transactions/<id>/corrections`

    {"void_reason": "Typed 5000 for 500", "replacement": {"amount": 500, "date": "2026-12-22", "reference_code": "QWE222"}}

Give at least one of `amount` (above 0), `date` (today or earlier, Nairobi time) and `reference_code`; what is left out is
kept. The payment is voided (`voided_by`, `voided_at`, `void_reason`) and its receipt voided. A replacement payment is
posted with the right values, linked both ways (`corrected_from_transaction_id` on it, `replacement_transaction_id` on
the voided one), with a new receipt. Voiding releases the payment's reference, so the replacement keeps the same M-Pesa
code unless a new one is given (since 2026-12-23; before, its `reference_code` was null). The voided payment still shows the
code. A reference is unique per farm among entries that are not voided: a payment cancelled or corrected frees its code,
and two live entries never share one. The buyer's balance moves by the difference.

201: `{"voided_transaction", "replacement_transaction", "customer"}`; show the balance from `customer`.

**Cancel** (it never happened): `POST /api/finance/transactions/<id>/cancel`, `{"void_reason": "Paid by another buyer"}`.
The payment and its receipt are voided, nothing is posted, and the buyer owes its amount again.
200: `{"voided_transaction", "customer"}`.

Income and the amount paid count only posted entries, so a corrected payment counts once, at its right amount, and a
cancelled one not at all. Each step has an audit row (`VOIDED_AND_REPLACED` and `CREATED_AS_CORRECTION`, or `VOIDED`)
with who, the reason, the old and new amount, day, reference and balance.

404 `NOT_FOUND`: not one of the farm's entries. 422 `UNPROCESSABLE`, nothing changed: no `void_reason`; not a posted
payment, or already corrected; not on a buyer's balance (a Buyers-ledger payment spread over sales, or one naming no
buyer); nothing to correct; a `category` or `cost_class` (a payment keeps its category); a `date` in the future or not
YYYY-MM-DD; an `amount` of 0 or less; a `reference_code` that an entry not voided has. An income or expense entry is corrected through the
same `/corrections` route as before, and refuses `date` and `reference_code`.

### Income that was really the buyer's payment

`POST /api/finance/transactions/<id>/convert-to-payment`, `{"reference_code": "QWE123"}`

For a posted income entry that names a buyer (`customer_id`). It is voided, and the same amount is posted as the buyer's
payment on the same day, with a receipt; the balance goes down by it. `reference_code` is required as for any payment: not
for cash, nor when the entry has a reference (an M-Pesa code) of its own. As in a payment correction, a `reference_code`
sent wins; else the entry's own code moves to the payment (since 2026-12-23; before, the payment had none), and the voided
entry keeps it on record.

201: `{"voided_transaction", "replacement_transaction", "customer"}`. 404 `NOT_FOUND`. 422 `UNPROCESSABLE`, nothing changed:
not posted income, no buyer on it, already converted, or the reference is missing or used before. Permission `ledger.correct`.

New income cannot name a buyer (`POST /api/finance/ledger` refuses it), so this is for older entries.
