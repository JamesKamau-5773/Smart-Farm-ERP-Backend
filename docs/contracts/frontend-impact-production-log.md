# Frontend impact: Production Log (BR-047, BR-048, BR-049)

For the Production Log (`pages/operations/productionLog.jsx`, `hooks/useVerifyMilkRecord.js`,
`lib/backendApi.js`, `lib/milkRecords.js`). Full contract: `docs/contracts/production-log.md`.
The requests are on the frontend's `production-log-load` branch (`BACKEND_REQUESTS.md`); nothing
there is marked done by the backend.

## BR-047: verify answer

- New on the verify answer: `verified_by_name` and `day_status`.
- `day_status` is the row's status after the verify, as `/production/yield/daily` would send it.
  The one-day re-read after each verify can go (TODO(BR-047) in `useVerifyMilkRecord.js`).
- `verified_by_name` is also on every milk record and daily entry, so "Verified by" can show in the
  session and details.
- Nothing removed or renamed.

## BR-048: slim daily entries (opt-in)

- **Action needed:** send `view=slim` on `GET /production/yield/daily` (`listDailyYield`). Without
  it the answer is unchanged (the full entry), so the frontend currently deployed from
  `development`, which reads the cow and date from each entry, keeps working.
- With `view=slim`, each session entry has exactly the §1 fields (`id`, `litres`, `record_count`,
  `status`, `timestamp`, `milker_id`, `milker_name`, `recorded_by`, `recorded_by_name`,
  `recorded_by_is_milker`, `recorded_via`, `verified_at`, `verified_by_name`); the cow-day drops
  `milker_names`. Take the cow, bucket and date from the cow-day (`normalizeDailyYieldRow` on
  `production-log-load` already does). `recorded_at` (BR-029) is not sent yet.
- Size: 159 KB → 90 KB per 100 cow-days (−44%); about 25% faster per page.
- An unknown `view` is 400 `VALIDATION_ERROR` (`fields.view = invalid`).
- Backlog: slim becomes the default once every deployed frontend sends `view=slim` or falls back
  to the cow-day.

## BR-049: calf feedings

- New parameters on `GET /production/milk-dispositions`: `limit` (1 to 200, newest first),
  `date_from`, `date_to` (inclusive, farm-local), alongside `date` and `calf_id`.
- `count` and `total_liters` still cover every matching feeding, so "Recent calf feedings" can ask
  for `limit=5` and keep the totals right (TODO(BR-049) in `productionLog.jsx`).
- Without the new parameters the answer is unchanged.
