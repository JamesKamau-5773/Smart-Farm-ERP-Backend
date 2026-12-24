# Animal statuses, breeding events and dry cows

Two independent facts. Neither hides nor changes the other.

| Field | Values | Null |
| --- | --- | --- |
| `milking_status` | `Calf`, `Heifer`, `Lactating`, `Dry` | Unknown: an older version saved "Pregnant" here, or she was added as having calved without a status. Ask the farmer to choose one. |
| `breeding_status` | `Open`, `Bred - Pending` (served, awaiting the check), `Pregnant`, `Not Applicable` (under 12 months) | Never |
| `dry_date` | `YYYY-MM-DD`, the day she was dried off | Not dry, or the day was not recorded |
| `has_calved` | `true`, `false`. True whenever she has a last calving date or is Lactating or Dry | Nobody said |
| `last_calving_date` | `YYYY-MM-DD`. The same everywhere; the three counts below start from it | Never calved, or the day is not known |
| `days_since_calving` | Whole days from `last_calving_date` to today | No `last_calving_date` |
| `days_in_milk` | The same number, only while she is `Lactating` | Not `Lactating`, or no `last_calving_date` |
| `drying` | When to dry her: an object, see [Drying](#drying) | Never; its fields are null when nothing applies |
| `drying_question` | `suspected_dry`, `missing_records`: what [the drying list](#the-question-did-she-dry-by-herself) asks about her (`question` there) | Nothing to ask |
| `days_open` | Whole days from `last_calving_date` to the insemination that made her pregnant, or to today while she is not `Pregnant` | No `last_calving_date`, or she is `Pregnant` from an insemination nobody recorded |

Today is the farm's day (Africa/Nairobi). An undone calving counts in none of them, and an insemination from
before her last calving never ends `days_open` (it used to, which gave 0).

Deprecated, unchanged for now: `current_status` (and `status` where it repeats it) shows `Pregnant`
in place of the milking status (null for a cow added as having calved without a status). `pregnancy_status`
is the old name of `breeding_status`. `lastCalved` and `last_calved` are copies of `last_calving_date`.

## Reading

All these fields and `sire_name` (the three counts not in `GET /api/herd/cows`) are in: `GET /api/herd`, `GET /api/herd/<id>`, `GET /api/animals/<id>`,
`GET /api/herd/cows`, the answers of `POST /api/herd`, `PATCH /api/animals/<id>` and the photo
endpoints, and `mother` / `calf` in the calving answer.

* `GET /api/herd?milking_status=Lactating` is the batch milking list (pages and totals are filtered).
  An unknown value answers 400 `VALIDATION_ERROR`, `fields.milking_status = invalid`.
* Each row of `GET /api/herd` has `milk_per_day_liters`, her average a day (the `seven_day_average_liters` of her own
  page), null when nothing is recorded, and `milk_per_day_recorded_days`, the number of days it is over (0 to 7).
  They replace `milk`, which was always null.
* `summary.milking_count` and `summary.dry_count` count by `milking_status`.
* `summary.last_updated` (date-time, or null for a farm with no animals) is when any animal of the farm last
  changed, archived ones included. It is the same on every page and with every search or filter.

## Saving

`name` and `breed_status` (or `breed`) are optional on `POST /api/herd` and `PATCH /api/animals/<id>`. Left out
of a POST, null or empty, they are saved and returned as null, never as "Unnamed" or "Foundation". In a PATCH,
null or empty clears them and leaving them out keeps them. Animals saved earlier keep what they have. The POST answer now has `breed` and
`breed_status`. A calf registered with a calving takes the breed sent, else her dam's, else null.

`dam_id` of an animal that does not exist answers 400 `VALIDATION_ERROR`, `fields.dam_id = not_found`. 409 `CONFLICT`
now only means that an active animal has the tag.

`POST /api/herd` accepts `milking_status` and, for Dry, an optional `dry_date`. It also accepts:

| Field | Accepts | `fields` reason on 400 `VALIDATION_ERROR` |
| --- | --- | --- |
| `sire_name` | text | |
| `has_calved` | `true` or `false` (JSON booleans). Leave it out when unknown | `invalid`, `contradicts_milking_status` (false with Lactating or Dry) |
| `last_calving_date` | `YYYY-MM-DD`, only with `has_calved: true` | `has_calved_required`, `invalid`, `in_future`, `before_birth` |

`has_calved: true` with Calf or Heifer answers `fields.milking_status = has_calved`. With no milking status she
is saved as unknown (`milking_status` null), never Heifer. `PATCH` does not change `has_calved`.

`PATCH /api/animals/<id>` changes only the fields sent; a value sent back unchanged does nothing.

| Field | Accepts | `fields` reason on 400 `VALIDATION_ERROR` |
| --- | --- | --- |
| `milking_status` | the four values | `invalid` (also for "Pregnant"), `age_mismatch` (Calf until 12 months, Heifer after), `has_calved` |
| `dry_date` | a past or present day, only with Dry. Left out when drying her off: today. `null` for a cow already Dry clears a wrong date: she stays Dry with no known date, so milk is refused for every day | `invalid`, `in_future`, `before_calving`, `not_dry` |
| `breeding_status` | `Pregnant` (positive check), `Open` (negative check). Served comes from recording an insemination | `invalid` |
| `check_date` | the day of the check, any day from the insemination to today; left out: today | `invalid`, `in_future`, `before_insemination` |
| `confirmation_method` | optional: `ultrasound`, `palpation`, `lab_test`, `no_return_to_heat`, `other` | `invalid` |

A check confirms (`Pregnant`) or fails (`Failed`) her latest insemination still `Pending` on that day;
with none, a positive check links nothing, and a negative one fails the insemination that was confirmed. `check_date` and `confirmation_method` are also accepted by
`PATCH /api/v1/breeding/insemination/<id>/outcome` and `PUT /api/operations/breeding-logs/<id>/status`.

A result can be recorded from the insemination date on; the check being due is only a reminder. Every insemination in
`GET /api/breeding` (and `/api/operations/breeding-logs`) and in the answers to saving one or its outcome has:

* `can_record_result`: true while its outcome is `Pending`, from the insemination date on. Offer Pregnant and Failed
  when it is true. Do not use `pregnancy_check_due` for that.
* `pregnancy_check_due`: true while `Pending` from day 45 on. A reminder only, like `return_to_heat_check_due` (days 21 to 44).

For the inseminations still waiting for a result, ask `GET /api/breeding?status=pending&page=1&per_page=20`.
`meta.total` is the true number of them on the farm, whatever the page: show that, never the length of `items`.
The counts in `summary` are only the checks that are due.

On `PATCH /api/animals/<id>`, a positive check dated before her pending insemination still links nothing, as above.

A new insemination on a pregnant cow makes her `Bred - Pending`. Calving makes her `Lactating` and `Open`.

When a pregnancy ends without a calving (negative check or new insemination), the confirmed insemination
becomes `Failed`. A `Calved` insemination with a calving recorded is final: giving it another outcome answers
409 `CONFLICT`; undo the calving instead. With no calving recorded it can be corrected to `Pregnant` or `Failed`
(only `Failed` when she was inseminated again since). That also clears the last calving date if marking her
Calved had set it, but her milking status stays Lactating: ask the farmer to check it. An
outcome recorded on an insemination older than the confirmed one changes that insemination only, not the cow.

Both outcome routes return the saved insemination in `insemination`, in the form of `insemination_details` below
(`id`, `date`, `bull_name`, `straw_code`, `outcome`, `expected_calving_date`), beside the fields they had.

Saving the outcome an insemination already has answers 200 as usual and adds no timeline event. With
`Pregnant` or `Failed`, a `check_date` or `confirmation_method` sent along updates the event that announced it
(`event_date`, `pregnancy_details.confirmation_method`); what is left out or null stays as it was. The same
works with `PATCH /api/animals/<id>` and `breeding_status: Pregnant`. Only when that outcome has no event yet
(set by an older version or a data repair) is its one event written. With `Calved` they are ignored.

## Recording an insemination

`POST /api/operations/breeding-logs` and `POST /api/breeding` refuse a second insemination of the same cow on
the same date with the same bull or straw, whatever the outcome of the first. Nothing is saved: no record, no
fee, no straw used, and the first insemination stays as it is.

    409 {"code": "DUPLICATE_INSEMINATION", "error": "...", "details": {"existing_id": 14, "date": "2026-03-10"}}

For a genuine second service, ask the farmer, then send the same body with `"confirm_repeat": true` (a JSON
boolean; `"true"` and `is_repeat_service` do not count). It is saved like any new insemination, so the first
usually becomes `Failed`. Leave out a `heat_observation_id` the first one already uses: it can be linked only once.

The bull is compared by name, straw code or the vet's sire code, ignoring capitals and extra spaces. A retry
with the same `Idempotency-Key` still gets the first answer back. Use a new key with `confirm_repeat`, because
the body is different.

`PUT /api/operations/breeding-logs/<id>` follows the same rule: an edit that would make an insemination match
another one is refused with the same error and accepted with `"confirm_repeat": true`. Editing other details
(technician, fee, certificate) never asks, even on a confirmed repeat.

## Semen stock

`GET /api/operations/semen-inventory` answers an object (it used to be the bare list):

    {"items": [{"id": 3, "bull_name": "Maplewood", "straw_code": "RE43ERT", "stock_level": 7, ...}],
     "summary": {"total_straws": 11}}

`total_straws` is the sum of `stock_level` over the farm's stock, 0 when there is none.

## Milk for a dry cow

Every way of recording milk, and moving a record to another day, answers 400 `COW_DRY_ON_DATE` when she
was dry on the milking date. Earlier days are accepted, so late offline entries still save.

    {"code": "COW_DRY_ON_DATE", "error": "...",
     "details": {"cow_id": 42, "milking_date": "2026-12-17", "dry_date": "2026-12-12"}}

`details.dry_date` is null when the day is not recorded (then every day is refused) or when the dry
period has ended with a calving.

## One milk record per cow, milking date and session

Recording: `POST /api/production/yield`, `POST /api/operations/cows/<id>/milk`,
`POST /api/operations/livestock/<id>/milk`, `POST /api/operations/api/lab/entries` and
`POST /api/operations/api/clerk/entries`. `milking_date` (`YYYY-MM-DD`) is required on all of them:

    400 {"code": "VALIDATION_ERROR", "error": "milking_date is required.", "fields": {"milking_date": "required"}}

`fields.milking_date = invalid` when it is not a date, and `in_future` when it is after today in Nairobi. An edit
that sends a future `milking_date` is refused the same way, and nothing is saved. The day the request arrives is never used, so an
offline entry must carry the date it was made for.

A second record for the same cow, date and session is refused, and so is an edit
(`PATCH /api/production/yield/<id>`) that moves a record onto a taken one. Nothing is saved or changed:

    409 {"code": "DUPLICATE_MILK_ENTRY", "error": "...", "existing_log_id": 258}

In an edit, `milking_date` stays optional: left out, the record keeps its date. A deleted record does not count.
Litres and milker can always be corrected, also on one of two records saved twice in the past.

A batch is one request per cow, each with its own `Idempotency-Key`; there is no batch route. A duplicate
answers 409 for that cow only, and the others are saved. A retry with the same key gets its first answer back;
the same key with a different body answers 422 `IDEMPOTENCY_KEY_REUSED` (it used to answer
`INVALID_IDEMPOTENCY_KEY`, which now only means an empty, too long or missing key).

WhatsApp never asks for a date: it records the day (Africa/Nairobi) on which the farmer sent the message with
the litres, even when that message arrives late or Confirm comes after midnight. The question and the answer
show it: `Save 12.5L for C-1 (Evening, 16 Dec 2026)?`. A duplicate is answered in the chat.

## WhatsApp herd list

One line per animal with both statuses: `- 002: milking Lactating, breeding Pregnant` (an unknown milking
status reads `not confirmed`).

## Drying

A cow counts as milked until a person confirms she is dried. No date, reminder or question changes
`milking_status`: an overdue cow stays `Lactating` and on the milking list.

### `drying`, with the status fields of every animal

    {"due_date": "2026-12-20", "source": "farm", "state": "upcoming", "days_left": 2,
     "expected_calving_date": "2027-02-18"}

| `state` | Meaning |
| --- | --- |
| `none` | Nothing to do. She is not both Lactating and Pregnant (all other fields null), or the day is more than 14 days away. Then the other fields are filled: her own planned date is read from `due_date`, however far away it is |
| `upcoming` | 1 to 14 days before |
| `due` | Today |
| `overdue` | The day has passed; `days_left` is negative |
| `no_calving_date` | Lactating and Pregnant, but with no expected calving date and no date of her own |

`source` is `cow` (her own planned date) or `farm` (expected calving minus the farm's setting). It is worked out on
every request, so a new setting moves every cow still milked; a cow already dried keeps her `dry_date`.

### The farm's setting

`GET` and `PATCH /api/farm/settings`: `days_to_dry_before_calving`, a whole number from 30 to 90, 60 unless changed.
Anything else answers 400, `fields.days_to_dry_before_calving = invalid`. Every answer, GET and PATCH, has `warnings`, empty
unless the farm's number is below 45 (a number below 45 is saved all the same). The message no longer starts with "Saved.":

    "warnings": [{"code": "SHORT_DRY_PERIOD", "field": "days_to_dry_before_calving", "message": "..."}]

### Her own planned date

`PATCH /api/animals/<id>` with `planned_dry_date` (`YYYY-MM-DD`, or null to go back to the farm's setting). It is for
this pregnancy only: it is cleared when the pregnancy ends, she is served again, dried, calves or leaves the herd.
Undoing a calving brings it back. Read it from `drying.due_date` when `drying.source` is `cow`.

| `fields.planned_dry_date` | When |
| --- | --- |
| `invalid` | Not a date |
| `not_before_calving` | On or after her expected calving date; also when a new `due_date` would make it so |
| `before_last_calving` | Before her last calving |
| `not_milking_and_pregnant` | She is not both Lactating and Pregnant |

### Confirming she is dried

`POST /api/animals/<id>/dry-off` (capability `herd.animal.dry_off`: whoever may change her milking status)

| Field | Accepts | `fields` reason on 400 `VALIDATION_ERROR` |
| --- | --- | --- |
| `reason` | `planned`, `natural`, `illness`, `other` | `required`, `invalid` |
| `dry_date` | optional; left out: today | `invalid`, `in_future`, `before_calving` |
| `notes` | optional text | `invalid` |

200: `{"message", "animal": {"id", "tag_number", "name", and her statuses}, "event": <the timeline event>}`.

| Answer | When |
| --- | --- |
| 409 `COW_NOT_LACTATING`, `details`: `cow_id`, `milking_status` | She is not Lactating, or has left the herd |
| 409 `MILK_AFTER_DRY_DATE`, `details`: `cow_id`, `dry_date`, `milk_dates` | Milk is recorded on or after that day. The list has every such day |
| 404 `NOT_FOUND` | No such animal on this farm |

A cow with milk recorded today cannot be dried with today's date, and a future date is refused: she can be confirmed
tomorrow.

Saving `milking_status: Dry` in the edit form works as before and also ends the reminder. It adds no timeline event and
does not look for later milk.

The event has `event_type: dry_off`, category `Breeding`, and `drying_details` (null on every other event):

    {"dry_date": "2026-12-16", "reason": "natural", "notes": null, "expected_calving_date": "2027-02-06",
     "confirmed_by": {"id": 7, "name": "Wanjiku Kamau"}, "confirmed_at": "<date-time>"}

### The question: did she dry by herself?

The system only asks; a person answers. `question` in the list below is one of:

* `suspected_dry`: on each of her last 5 recorded days, all since her last calving, her total was 1 L or less.
* `missing_records`: no milk recorded for her on the 5 days before today, nor today, while other cows were recorded on each of
  those 5 days. Word it as "Did you forget to record?", never as "she is dry". If the farm skipped one of those days,
  nobody is asked. A cow that calved or was added during those days is not asked about.

A cow gets one question at most, `suspected_dry` first. While she is `suspected_dry`, no milk drop alert is added for her.

* She is dry: `dry-off` with `reason: natural`.
* She is still milked: `POST /api/animals/<id>/still-milking`, no body, same capability and 409 `COW_NOT_LACTATING`.
  The question stays away for 14 days. A second tap gives the first answer back:

      {"message": "...", "cow_id": 42, "answered_by": {"id": 7, "name": "Wanjiku Kamau"},
       "answered_at": "<date-time>", "hidden_until": "2027-01-01"}

  `hidden_until` is the first day she may be asked about again.

### The list

`GET /api/herd/drying?state=&page=&per_page=`, for the roles of `GET /api/herd`:

    {"items": [{"id": 42, "name": "Success", "tag_number": "S-009", "milking_status": "Lactating",
                "drying": {...}, "question": null, "last_milk_date": "2026-12-17"}],
     "counts": {"upcoming": 0, "due": 1, "overdue": 0, "no_calving_date": 0, "suspected_dry": 0, "missing_records": 0,
                "to_dry": 1},
     "meta": {"page": 1, "per_page": 20, "total": 1, "pages": 1}}

`state` is one of the first six names in `counts` (not `to_dry`); left out, the list has the cows in any of them. Anything else answers 400,
`fields.state = invalid`. The earliest due date comes first, cows without one last. `counts` is for the whole farm
whatever the filter. A cow can be in two counts (overdue and `missing_records`), so do not add them up.
`to_dry` is the one total of cows to dry: those whose `drying.state` is `upcoming`, `due` or `overdue`, each counted once.
`GET /api/herd` has the same counts in `summary.drying`, whatever was searched.

### The reminder

One notification a day at most per farm, at 06:00, listing the cows 14 days before, on the day, and every 7 days while
overdue. Cows in question and cows without a calving date are in the list above, not in reminders.

In `GET /api/v1/notifications` every item now has `details`, null except for kind `DRYING_REMINDER`:

    {"cows": [{"cow_id": 42, "name": "Success", "tag_number": "S-009", "state": "overdue", "due_date": "2026-12-10",
               "source": "farm", "days_left": -8, "expected_calving_date": "2027-02-08", "milestone": "2026-12-17"}]}

They are the cows as they stood that day (`milestone`: the reminder day she had reached). `cow_id` of the notification is null.

Each person now gets only the kinds they can act on: `DRYING_REMINDER` goes to whoever has `herd.animal.dry_off`, the
breeding and heat kinds to the same people as before. So `notifications.view` now includes farm hands with the herd page,
who see drying reminders only. `unread_count` and read-all follow the same rule.

## Figures without a record

Null means nothing was recorded; 0 only that 0 was recorded. Before, these were 0:

* `yesterday_yield_liters` and `seven_day_average_liters` (null when none of the 7 days before today has a record;
  otherwise the total divided by the days that have one, no longer by 7). `seven_day_recorded_days` beside it is that
  number of days, 0 to 7. A recorded 0 counts as a day.
* `GET /api/animals/<id>/milk-history`: `total_logged`, `average_yield`, `peak_yield` and their copies `total`, `average`, `peak`.
  `session_count` stays 0.
* `GET /api/reports/animal-economics/<id>`: `lifetime_milk_contribution.saleable_milk_liters`.

## What a health record must have

| Field | `POST` | `PATCH` |
| --- | --- | --- |
| `cow_id` (the cow) | required | left out, null or empty: the saved one stays |
| `visit_date` (the date) | required | left out, null or empty: the saved one stays |
| `follow_up_status` (the treatment status) | required | left out, null or empty: the saved one stays |
| `follow_up_date` | required only with `Scheduled` | required only when changing to `Scheduled` with none saved |
| `reason_for_visit` (signs of sickness), `diagnosis`, `medications`, `recommendations` (follow-up instructions) | optional | optional; null or empty clears it |

Everything else is optional too. A missing required field answers 400 `VALIDATION_ERROR` with each one in `fields`, e.g.
`{"cow_id": "required", "follow_up_status": "required"}`.
An optional field that is left out, null or empty is saved as null and returned as null; only `medications` is returned as
`[]`. Records saved earlier are unchanged: they may have no status, and saving an edit does not ask for one.

The record's timeline event has the signs of sickness as its `title`, or "Health record" without them. A title is at most 120
characters: longer text is cut and ends in `…`. The record itself keeps the full text (`reason_for_visit`). The same holds for
the diagnosis of `POST /api/clinical/cows/<id>/medical`, and for the `title` of an event added by hand
(`POST /api/animals/<id>/events`). That one has no record behind it, so only the shortened title is kept: put long text in
`description`.

## Medicine

`medications` is a list of texts in every health answer, `[]` when none was recorded:

    "medications": ["Penicillin 10 ml", "Oral rehydration salts (2 L twice daily)"]

* Where: every health record (`/api/clinical/vet-visits`, `/api/medical/records`), the `record` of
  `POST /api/clinical/cows/<id>/medical`, each row of `GET /api/safety/dashboard` and `GET /api/veterinary/hardlocks/active`,
  and the `event_data` of a health event on the timeline when it says anything about medicine.
* `{name, dose}` entries of older records are returned as `"name (dose)"`. The saved rows are not changed.
* `POST` and `PATCH` of a health record: send a list of texts; each is one medicine, commas included. One text is still
  accepted and split at its commas, and so are `{name, dose}` entries; both are saved as a list of texts. Anything else
  answers 400, `fields.medications = invalid`.
* `POST /api/clinical/cows/<id>/medical` still takes one text, `medication`, and returns it as a list of one. Its answer no
  longer has `medication`, nor has the `event_data` of its event.
* The rows of the safety dashboard and the active hard locks also keep `medication`, the same medicine as one text or null,
  because the app still reads it. Read `medications` instead.

## Severity and status of a health record

On `POST /api/clinical/vet-visits` (and `/api/medical/records`) and `PATCH /api/medical/records/<id>`:

* `severity`: `Low`, `Medium`, `High`, or null. Left out of a POST, null or empty, it is saved and returned as null, never
  as `Medium`. In a PATCH, null or empty clears it. Records saved earlier keep theirs, so an old `Medium` may be one
  nobody chose. Anything else answers 400, `fields.severity = invalid`.
* `follow_up_status`: `Not Required` (the app's "Under treatment"), `Pending`, `Scheduled` ("Follow-up due"),
  `Completed` ("Closed"), `Overdue`, `Cancelled`. Null only on records saved before it was required. The one sent is the one saved, with or without a `follow_up_date`. `Completed`
  sets `follow_up_completed_at`, which stays while the record is completed. Any other status clears it (reopening by `PATCH` or
  `follow-up/schedule`), and completing again sets a new one. `Scheduled` still needs a `follow_up_date`. Anything else answers 400, `fields.follow_up_status = invalid`.
* With no status, null or empty, a POST answers 400, `fields.follow_up_status = required`. Show null on an older record as no
  status, never as "Under treatment". Records saved earlier keep theirs, so an old `Not Required` may be one nobody chose.
* In a PATCH, no status, null or empty keeps the saved one (unlike `severity`). Adding a date does not change the status either.
  Only `follow_up_required: false` on a record left without a date turns `Pending`, `Scheduled` or `Overdue` into null.

`GET /api/clinical/vet-visits/follow-ups/pending` lists the records still waiting for a follow-up. The rule is the same for
new, edited and older records:

| Status | With a `follow_up_date` | Without one |
| --- | --- | --- |
| `Completed`, `Cancelled` | not listed | not listed |
| `Pending`, `Scheduled`, `Overdue` | listed | listed |
| `Not Required` ("Under treatment") | listed | not listed |
| null | listed | listed only when `follow_up_required` was sent as true |

`follow_up_required` is saved by that rule on every POST, and on every PATCH that sends a follow-up field.

### The Medical Records figures

`GET /api/clinical/vet-visits/summary`, for the roles of the records (farmer and vet): the whole farm's, 0 when there are none.

    {"open_count": 4, "critical_count": 1, "follow_ups_waiting_count": 3, "resolved_count": 9}

| Figure | Counts |
| --- | --- |
| `open_count` | Status `Not Required` ("Under treatment"), `Pending`, `Scheduled` or `Overdue`, and an older record without a status while a follow-up waits |
| `critical_count` | The open cases (as `open_count`) with severity `High`. It drops when a case is completed or cancelled |
| `follow_ups_waiting_count` | Follow-ups due: exactly the records of `follow-ups/pending` above |
| `resolved_count` | Status `Completed`. `Cancelled` is neither open nor resolved |

The date of a follow-up is `follow_up_date`, but it does not decide whether it counts: past, today and future dates all count
until the record is `Completed` or `Cancelled`, and so do open follow-ups without a date. So the figure is not "due today".

## The vet's name on a health record

`vet_name` is optional on `POST /api/clinical/vet-visits` (and `/api/medical/records`) and on `PATCH /api/medical/records/<id>`, and is in
every answer. Left out of a POST, null or empty: null. `fields.vet_name`: `invalid`, `too_long` (over 120 characters).
`updatedBy` still becomes the remark "Updated by ..." and never the vet's name, so do not fill it in for the user.

## Recording a calving

`GET /api/animals/calving-options` answers what to offer:

    {"calving_ease": ["Normal", "Assisted", "Difficult", "Caesarean"], "delivery_outcome": ["Live Birth", "Stillborn"]}

* `delivery_outcome` is required on every route that records a calving. Missing or empty answers 400,
  `fields.delivery_outcome = required`, and nothing is saved. It used to be saved as `Live Birth`.
* `calving_ease` is optional, and null when not given (it used to become `Normal`). Anything outside the list answers 400,
  `fields.calving_ease = invalid`. Capitals do not matter, and the older `Unassisted` is saved as `Normal`.

## Timeline

`GET /api/animals/<id>/events?category=Breeding` filters on the server; `meta.total` and `meta.pages`
are the filtered totals. `category`: `All` (default), `Health`, `Breeding`, `General`; anything else
answers 400, `fields.category = invalid`. Breeding covers inseminations, breeding status changes, heat
observations, calvings, a calf's own birth (`birth`) and drying confirmed with `dry-off` (`dry_off`). Each event has `category`,
`insemination_details`, `pregnancy_details`, `calving_details` and `drying_details`.

`insemination_details` is the insemination as it stands now; null for every other event, and for a
breeding note with no insemination record:

    {"id": 17, "date": "2026-10-01", "bull_name": null, "straw_code": "RE43ERT",
     "outcome": "Pregnant", "expected_calving_date": "2027-07-08"}

`outcome`: `Pending`, `Pregnant` (confirmed), `Failed` (unsuccessful), `Calved`. Read it from here: the
description no longer mentions the outcome, and `event_data.status` is what it was when the event was saved.

`pregnancy_details` is null unless the event is "marked Pregnant", otherwise the following, with null for
anything not recorded:

    {"insemination": {"id": 17, "date": "2026-10-01", "bull_name": null, "straw_code": "RE43ERT"},
     "expected_calving_date": "2027-07-08",
     "confirmation_method": null,
     "recorded_by": {"id": 7, "name": "Wanjiku Kamau"}}

`straw_code` is the vet's sire code when the straw was not from the farm's stock. `recorded_by.name` is
null when that person has no name saved.

## Undoing a calving

Every timeline event has `calving_details`; null unless it is a calving:

    {"calving_id": 20, "date": "2026-09-11",
     "calves": [{"id": 53, "name": "Success", "tag": "S-009", "sex": "Female", "delivery_outcome": "Live Birth"}],
     "can_undo": false, "blocked_by": ["calf_has_records"],
     "needs_milking_status": true, "undone": null}

* `calves`: the calf registered with the calving and its twins (her other calves born that day). `sex` and
  `delivery_outcome` are each calf's own, as saved, null when not recorded. The app sends `Female` or `Male`, and
  `Live Birth` or `Stillborn`; other text is possible, so show an unknown value as it is. Older
  calvings recorded without an outcome were saved as `Live Birth`. A stillbirth registers no calf, so `calves` is empty: its outcome is
  in the event's `event_data.delivery_outcome`.
* `can_undo`: nothing blocks it and the signed-in user may do it. Capability `herd.calving.undo`: the farm owner,
  and the people the owner gave it to (below). Everyone else gets 403 `FORBIDDEN` from the undo route. Archiving an
  animal is separate (`herd.animal.archive`) and has not changed.
* `needs_milking_status`: the calving was saved before her earlier state was kept, so the farmer must say what she was.
* `undone`: `{"at": "<date-time>", "by_name": "Wanjiku Kamau", "reason": "Wrong cow"}`, `by_name` null when that
  person has no name saved. An undone calving stays on the timeline and counts nowhere else.

### Who may undo a calving

Every staff record (`GET /api/hr/staff`, `GET /api/hr/staff/<id>`) has:

* `can_undo_calvings`: the owner gave this person the permission, or this person is an owner. They also need the herd page.
* `can_change_undo_access`: the signed-in user may change it. True only for the farm owner (capability
  `staff.calving_undo.grant`), and false on an owner's own record and on staff without a login.

`PATCH /api/hr/staff/<id>/page-access` with `{"can_undo_calvings": true}` gives it, `false` removes it. It can be sent
with `page_access` or alone, and neither changes the other. The answer has `employee_id`, `user_id`, `page_access` and
the two fields above. It applies from the person's next request.

| Answer | When |
| --- | --- |
| 403 `FORBIDDEN` | anyone but the farm owner, the Staff Registry page or not |
| 400 `VALIDATION_ERROR`, `fields.can_undo_calvings` | `invalid`: not true or false. `owner_always_has_it`: the person is an owner |

### The undo itself

`POST /api/animals/<mother_id>/calvings/<calving_id>/undo`

| Field | Accepts | `fields` reason on 400 `VALIDATION_ERROR` |
| --- | --- | --- |
| `reason` | required, at most 200 characters | `required`, `invalid`, `too_long` |
| `milking_status` | required when `needs_milking_status`, otherwise ignored | `required`, `invalid`, `age_mismatch`, `has_calved` |
| `dry_date` | optional, with Dry, as above; otherwise ignored | as in the PATCH table |

200: `{"message", "calving": <calving_details>, "mother": {"id", "tag_number", "name", "due_date", and her statuses}}`.
She is as she was before the calving, its insemination has its earlier outcome again (`Pregnant` when that was
not saved), and its calves are archived. A drying-off recorded after the calving goes with it.

| Answer | When |
| --- | --- |
| 409 `CALVING_UNDO_BLOCKED`, `details.blocked_by` | One or more of the codes below |
| 409 `CONFLICT` | Already undone |
| 403 `FORBIDDEN` | Not allowed |
| 404 `NOT_FOUND` | Not a calving of this animal, or another farm's |

| Code | Meaning |
| --- | --- |
| `calf_has_records` | A calf has feeding, health, milk, breeding or cost records, notes, or calves of its own |
| `calf_left_herd` | A calf was sold, died or was archived |
| `later_breeding` | The mother has a later heat, insemination, pregnancy or calving. Undo the latest calving first |
| `later_milk` | Milk was recorded from that day on, and she would not be Lactating again |

With `needs_milking_status`, `later_milk` depends on the status sent, so it appears only in the answer to the POST.
