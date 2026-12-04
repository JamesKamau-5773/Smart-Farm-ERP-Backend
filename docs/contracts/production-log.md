# Production Log: API contract (BR-047, BR-048, BR-049)

The verify answer, the daily milk list's slim entry, and the calf feedings list. All three need a
session and are scoped to the session's tenant. Every status, total and name is the backend's; the
frontend only displays them. Farm days are farm-local (Africa/Nairobi) calendar days.

## Verify answer (BR-047)

`PATCH /api/production/yield/:id/verify` answers 200 with the milk record (the same fields as
`GET /api/production/yield`) and one more field:

| Field | Type | Meaning |
|---|---|---|
| `verified_by_name` | string or null | The verifier's real name, by the same rule as `recorded_by_name` (BR-033: never an email or phone number). Null when unverified or the verifier has no real name. |
| `day_status` | `VERIFIED` \| `RECORDED` \| `FLAGGED` \| `ISOLATED` | The status of this record's cow-day (same cow, same farm day) after the verify: exactly the `status` `/production/yield/daily` sends for that row. |

- Verifying an already verified record changes nothing and answers the same way.
- `verified_by_name` is on every milk record the backend sends (`/production/yield`, its detail,
  `/production/yield/daily` entries), so the lists and the verify answer agree.
- `day_status` is on the verify answer only. A cow-day's status is its most serious record's:
  `ISOLATED`, then `FLAGGED`, then `RECORDED`, then `VERIFIED`.

```json
{
  "id": 9812, "cow_id": 42, "cow_tag": "SF-009", "status": "VERIFIED",
  "verified_by": 4, "verified_by_name": "Wanjiru Kamau", "verified_at": "2026-12-04T08:12:00+00:00",
  "day_status": "RECORDED",
  "…": "every milk-list field"
}
```

## Daily list: slim session entry (BR-048)

`GET /api/production/yield/daily` takes one more query parameter:

| Parameter | Values | Default |
|---|---|---|
| `view` | `full`, `slim` | `full` |

Anything else is 400 `VALIDATION_ERROR` with `fields.view = invalid`. `meta`, `summary`, paging,
filters and the cow-day's own figures are the same in both views.

**`view=full`** (or none): unchanged. Each session entry is the whole milk record (see
`frontend-impact-phase-1.md` C4), and the cow-day carries `milker_names`.

**`view=slim`**: each session entry carries exactly these fields:

| Field | Type |
|---|---|
| `id` | integer |
| `litres` | 1-dp decimal string |
| `record_count` | integer (more than 1 for duplicates saved before they were refused) |
| `status` | `VERIFIED` \| `RECORDED` \| `FLAGGED` \| `ISOLATED` |
| `timestamp` | ISO date-time |
| `milker_id`, `milker_name` | integer or null, string or null |
| `recorded_by`, `recorded_by_name`, `recorded_by_is_milker`, `recorded_via` | integer or null, string or null, boolean or null, string |
| `verified_at`, `verified_by_name` | ISO date-time or null, string or null |

The cow-day carries `key`, `day`, `bucket`, `cow_id`, `cow_tag`, `cow_name`, `sessions`,
`total_litres`, `avg_litres`, `vs_avg_litres`, `significant_drop`, `status` (no `milker_names`).
The entry leaves out what the cow-day already carries (cow, bucket, `milkingDate` = `day`, the
session = its key) and what the list doesn't show (`avg_litres`, `vs_avg_litres`,
`significant_drop`, `anomaly_detected`, `is_saleable`, `milker`, `log_id`, `verified_by`).

```json
{
  "key": "2026-11-25|42", "day": "2026-11-25", "cow_id": 42, "cow_tag": "SF-009", "cow_name": "Upendo",
  "bucket": { "year": "2026", "month": "2026-11", "week": "2026-W48", "day": "2026-11-25" },
  "sessions": {
    "Morning": { "id": 9812, "litres": "6.0", "record_count": 1, "status": "VERIFIED",
                 "timestamp": "2026-11-25T03:10:00+00:00", "milker_id": 7, "milker_name": "Wanjiru Kamau",
                 "recorded_by": 4, "recorded_by_name": "Wanjiru Kamau", "recorded_by_is_milker": true,
                 "recorded_via": "app", "verified_at": "2026-11-25T09:00:00+00:00",
                 "verified_by_name": "Wanjiru Kamau" },
    "Evening": null
  },
  "total_litres": "6.0", "avg_litres": "12.4", "vs_avg_litres": "-6.4", "significant_drop": false,
  "status": "VERIFIED"
}
```

Measured locally (test database, 100 cow-days, two sessions each, 30 days of history): **159 KB
full, 90 KB slim (−44%)**; the page answers in about 90 ms slim against 120 ms full, because a
slim page skips the per-record average history it doesn't send.

## Calf feedings (BR-049)

`GET /api/production/milk-dispositions`

| Parameter | Format | Meaning |
|---|---|---|
| `date` | YYYY-MM-DD | One farm day (not in the future). |
| `date_from`, `date_to` | YYYY-MM-DD | Inclusive farm-day range; either may be left out. |
| `calf_id` | integer | One calf. |
| `limit` | 1 to 200 | At most this many items. Without it, every match. |

- `items`: newest first, by date, then by the order they were recorded.
- `count` and `total_liters` (1 dp) cover **every** feeding the filters match, whatever `limit`.
- A bad date, a `date_from` after `date_to`, or a `limit` outside 1 to 200 is 400
  `VALIDATION_ERROR`.
- Without the new parameters the answer is as before.

```json
{ "items": [{ "id": 31, "type": "CALF_FEED", "date": "2026-12-04", "liters": 2.5,
              "calf": { "id": 9, "tag_number": "CALF-001", "name": "Young One" }, "…": "…" }],
  "count": 148, "total_liters": 371.5 }
```
