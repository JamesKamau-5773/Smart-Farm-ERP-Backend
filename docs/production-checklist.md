# Production checklist

Every manual production step, in deploy order, for each phase. All steps are done by a
person with access to Render and Neon; the code never connects to production. Keep this file
current: each phase adds its steps here.

Conventions: **[once]** a one-time step; **[each deploy]** repeated on every deploy.

> **Open hole in production:** `/mpesa/callback` is public on origin/main and lets anyone record a
> fake customer payment. Closed by 287f39c (Phase 0A); deploy it alone if 0A is delayed.

## Before any deploy [each deploy]

1. Take a Neon backup branch of the production database (Neon console → Branches → New
   branch from the production branch at the current point in time, named `pre-<phase>-<date>`).
2. Read the phase's section below and set its environment variables first ("Save only" if Render
   offers it, so the old code is not redeployed with them).

## Phase 0A — security fixes

1. [once] Change the production super admin's password (the account created between 2026-07-15
   and 2026-10-29 had a hard-coded password that was public).
2. [once] Run the read-only checks (users per role, where the super admin lives, what its tenant
   holds) from the Phase 0A report. If there is more than one `SUPER_ADMIN`, resolve it first: the
   migration refuses to run.
3. [once] Render environment:
   - set `MFA_ENCRYPTION_KEYS` (Fernet key; keep a copy in the password manager);
   - make sure `ALLOW_SUPER_ADMIN_BOOTSTRAP` is unset or `False`;
   - delete `BOOTSTRAP_SUPER_ADMIN_KEY`;
   - rotate `SECRET_KEY` and `JWT_SECRET_KEY` (at least 32 characters each; everyone signs in again).
4. Deploy. The log must show `Running upgrade p8a9b0c1d2e3 -> q9b0c1d2e3f4` and `-> r0c1d2e3f4a5`.
5. [once] Render Shell: `flask --app run:app platform status`, then `move-super-admin` or
   `split-super-admin` with `--dry-run`, then without it.
6. [once] Enrol the super admin's 2FA (curl steps in the Phase 0A report); store the 10 recovery
   codes offline.

## Phase 1 — foundations

Before deploying (environment first, "Save only"):

1. [once] **Set `APP_ENV=production` in the Render dashboard before deploying.** From this phase the
   app refuses to start on Render without it. (`render.yaml` declares it, but a service not synced
   from `render.yaml` needs it set by hand.)
2. [once] Email delivery: delete `AUTH_EMAIL_ASYNC` if it is set (it is no longer read). Leave
   `EMAIL_DELIVERY` unset: the default `sync` sends during the request. Until now production
   queued emails for a Celery worker that does not exist, so password-reset and verification
   emails were never sent. Set `EMAIL_DELIVERY=celery` only after a worker service exists.
3. [once] Check that `CLOUDINARY_URL` is set on the web service and `MEDIA_STORAGE` is unset.
   From this phase an upload in production without it is refused with
   `503 STORAGE_NOT_CONFIGURED` instead of being written to Render's disk, which is wiped on deploy.
4. [optional] `LOG_LEVEL` (default `INFO`). `SENTRY_DSN` turns on error monitoring (off when
   unset); install nothing else, `sentry-sdk` is in `requirements.txt`.
5. [optional] `IDEMPOTENCY_RETENTION_DAYS` (default 30) on the cron service below.

Deploy:

6. Deploy the web service. The log must show
   `Running upgrade r0c1d2e3f4a5 -> s1d2e3f4a5b6` (adds the `job_runs` table and an index on
   `idempotency_records.created_at`; no rows change). Log lines are now one JSON object each,
   with a `request_id`; every response carries an `X-Request-ID` header.
7. [once] Create the cron service `maziwa-job-purge-idempotency-records` (Render → Blueprints →
   sync `render.yaml`, or New → Cron Job with the settings in `render.yaml`): schedule
   `15 0 * * *` (UTC, 03:15 EAT), start command
   `flask --app run:app jobs run purge-idempotency-records`, and `APP_ENV`, `DATABASE_URL`,
   `SECRET_KEY`, `JWT_SECRET_KEY`, `AUTH_CODE_PEPPER` from the web service. **Cron services are
   billed separately** (per minute of run time; the job takes seconds).
8. [once] Trigger the cron job once by hand (Render → the cron service → Trigger Run). Its log
   ends with a JSON line `{"job": "purge-idempotency-records", "status": "succeeded", ...}`. The
   first run deletes every idempotency record older than 30 days; later runs a day's worth.
9. [once] Render Shell: `flask --app run:app uploads report` (read-only). It counts stored file
   references by where they point. Local `/uploads/...` references in production point at files
   Render has already deleted; they now answer `404 FILE_NOT_AVAILABLE`. Note the counts; do not
   change any rows (cleaning them up is a later, separate decision).
10. [once] Tell the frontend the response changes in
    [contracts/frontend-impact-phase-1.md](contracts/frontend-impact-phase-1.md) (token errors are
    401 with a string `code`; integer `code`s are gone).

## Phase 1b — cleanups

No migrations and no new environment variables.

1. [optional, after deploying] Render Shell: `flask --app run:app demo seed` rebuilds the public
   demo on the current accounting (charged sales, allocated buyer payments) right away. Without it
   the demo changes at its next daily refresh. It touches only the demo workspace.
2. [once] Run these read-only checks in the Neon SQL editor (they work on the schema before
   Phase 0A, so run them before or after deploying). Keep the output; change no rows. Any row is
   a finding to investigate before anything is corrected.

   - **C1**: records about a cow stored under a different tenant than the cow's.
   - **C2**: users who recorded something about a cow but belong to another tenant. A user who
     was moved to another tenant later shows up here too (a false positive): check when the user
     moved against when the record was written.
   - **C3**: calves whose dam is in another tenant.
   - **C4** (weak signal): cows in the lowest-id tenant that no one has ever recorded anything
     about. These are candidates only: a person judges each by tag number and name (is this cow
     really that farm's?).
   - **C5**: every customer payment recorded through the M-Pesa callback path
     (`POST /mpesa/callback` → `process_stk_callback` → `PaymentService.record_customer_payment`,
     which writes `recorded_by = 1`, no `payment_method` and the description
     `M-Pesa payment from <phone>`). M-Pesa payments have never been run in production, so
     **every row is suspect**. The two last columns say which mark matched; a payment that user 1
     recorded by hand without a method also matches the second one.
   - **C6**: how cooperatives are used: the number of cooperative tenants, then for each one its
     cows and its users by role (ids and counts only). In a cooperative every member FARMER can
     change every member's cows (see "Cooperative member ownership" in the backlog); this shows
     how many workspaces and people that affects.

   ```sql
   BEGIN READ ONLY;

   -- C1. Records about a cow written under a different tenant than the cow's.
   WITH refs AS (
     SELECT 'animal_events' AS source, cow_id, tenant_id FROM animal_events
     UNION ALL SELECT 'milk_logs', cow_id, tenant_id FROM milk_logs
     UNION ALL SELECT 'milk_tests', cow_id, tenant_id FROM milk_tests
     UNION ALL SELECT 'milk_drop_alerts', cow_id, tenant_id FROM milk_drop_alerts
     UNION ALL SELECT 'breeding_logs', cow_id, tenant_id FROM breeding_logs
     UNION ALL SELECT 'heat_observations', cow_id, tenant_id FROM heat_observations
     UNION ALL SELECT 'medical_records', cow_id, tenant_id FROM medical_records
     UNION ALL SELECT 'vet_visits', animal_id, tenant_id FROM vet_visits
     UNION ALL SELECT 'animal_yield_targets', animal_id, tenant_id FROM animal_yield_targets
     UNION ALL SELECT 'genetic_profiles', cow_id, tenant_id FROM genetic_profiles
     UNION ALL SELECT 'animal_cost_allocations', cow_id, tenant_id FROM animal_cost_allocations
     UNION ALL SELECT 'milk_dispositions (calf)', calf_id, tenant_id FROM milk_dispositions WHERE calf_id IS NOT NULL
   )
   SELECT c.id AS cow_id, c.tenant_id AS cow_tenant, r.source, r.tenant_id AS record_tenant, count(*) AS records
   FROM cows c JOIN refs r ON r.cow_id = c.id
   WHERE r.tenant_id <> c.tenant_id
   GROUP BY c.id, c.tenant_id, r.source, r.tenant_id
   ORDER BY c.id, r.source;

   -- C2. People who recorded something about a cow but belong to another tenant.
   WITH actors AS (
     SELECT 'animal_events.created_by' AS source, cow_id, created_by AS user_id FROM animal_events
     UNION ALL SELECT 'milk_logs.recorded_by', cow_id, recorded_by FROM milk_logs
     UNION ALL SELECT 'milk_logs.verified_by', cow_id, verified_by FROM milk_logs
     UNION ALL SELECT 'milk_tests.recorded_by', cow_id, recorded_by FROM milk_tests
     UNION ALL SELECT 'milk_drop_alerts.investigated_by', cow_id, investigated_by FROM milk_drop_alerts
     UNION ALL SELECT 'heat_observations.created_by', cow_id, created_by FROM heat_observations
     UNION ALL SELECT 'medical_records.vet_id', cow_id, vet_id FROM medical_records
     UNION ALL SELECT 'vet_visits.vet_id', animal_id, vet_id FROM vet_visits
     UNION ALL SELECT 'milk_dispositions.recorded_by (calf)', calf_id, recorded_by FROM milk_dispositions WHERE calf_id IS NOT NULL
     UNION ALL SELECT 'cows.hold_set_by', id, hold_set_by FROM cows
     UNION ALL SELECT 'audit_logs (Livestock)', entity_id, user_id FROM audit_logs WHERE entity_type IN ('Livestock', 'Cow')
   )
   SELECT c.id AS cow_id, c.tenant_id AS cow_tenant, a.source, u.id AS user_id, u.tenant_id AS user_tenant,
          u.role, count(*) AS records
   FROM cows c JOIN actors a ON a.cow_id = c.id JOIN users u ON u.id = a.user_id
   WHERE u.tenant_id IS DISTINCT FROM c.tenant_id
   GROUP BY c.id, c.tenant_id, a.source, u.id, u.tenant_id, u.role
   ORDER BY c.id, a.source;

   -- C3. Calves whose dam is in another tenant.
   SELECT c.id AS cow_id, c.tenant_id AS cow_tenant, d.id AS dam_id, d.tenant_id AS dam_tenant
   FROM cows c JOIN cows d ON d.id = c.dam_id
   WHERE d.tenant_id <> c.tenant_id
   ORDER BY c.id;

   -- C4. Weak signal: cows in the lowest-id tenant that nobody has ever recorded anything
   -- about (a misfiled cow is invisible to the farm that registered it).
   SELECT c.id AS cow_id, c.tag_number, c.name, c.created_at, t.id AS tenant_id, t.name AS tenant_name
   FROM cows c JOIN tenants t ON t.id = c.tenant_id
   WHERE t.id = (SELECT min(id) FROM tenants)
     AND NOT EXISTS (SELECT 1 FROM milk_logs m WHERE m.cow_id = c.id)
     AND NOT EXISTS (SELECT 1 FROM animal_events e WHERE e.cow_id = c.id)
     AND NOT EXISTS (SELECT 1 FROM breeding_logs b WHERE b.cow_id = c.id)
     AND NOT EXISTS (SELECT 1 FROM medical_records r WHERE r.cow_id = c.id)
   ORDER BY c.created_at;

   -- C5. Customer payments recorded through the M-Pesa callback path. The description is not
   -- selected: it holds the payer's phone number.
   SELECT t.id AS transaction_id, t.tenant_id, tn.name AS farm, t.customer_id, cu.name AS customer,
          t.amount, t.timestamp, t.reference_code, t.status,
          t.description LIKE 'M-Pesa payment from %' AS by_callback_description,
          (t.recorded_by = 1 AND t.payment_method IS NULL) AS by_user_1_without_method
   FROM transactions t
   JOIN tenants tn ON tn.id = t.tenant_id
   LEFT JOIN customers cu ON cu.id = t.customer_id
   WHERE t.category = 'PAYMENT' AND t.customer_id IS NOT NULL
     AND (t.description LIKE 'M-Pesa payment from %' OR (t.recorded_by = 1 AND t.payment_method IS NULL))
   ORDER BY t.timestamp;

   -- C6. Cooperative tenants: how many, then per tenant its cows and its users by role.
   SELECT count(*) AS cooperative_tenants
   FROM tenants WHERE lower(trim(tenant_type)) = 'cooperative';

   SELECT t.id AS tenant_id,
          (SELECT count(*) FROM cows c WHERE c.tenant_id = t.id) AS cows,
          u.role, count(u.id) AS users
   FROM tenants t LEFT JOIN users u ON u.tenant_id = t.id
   WHERE lower(trim(t.tenant_type)) = 'cooperative'
   GROUP BY t.id, u.role
   ORDER BY t.id, u.role;

   ROLLBACK;
   ```

## Phase 1c — backend requests

1. [once] Run this read-only count in the Neon SQL editor (before or after deploying); change no
   rows. It counts accounts with no real name (empty, or a phone number), by role, and staff
   records whose name is a phone number. No names are invented: from this phase those accounts
   get `account_flags.name_required: true` and their name is sent as `null` until the person sets
   one (`PATCH /api/auth/me` with `name`). Note the counts; the numbers say how many people the
   app will ask for a name.

   **C7**, in the same block: per farm (tenant id), the cow-day-session slots that hold more than
   one milk record (duplicates saved before the app refused them) and how many records they hold.
   `/yield/daily` shows the latest record of such a slot with `record_count`; nothing is merged or
   deleted. Ids and counts only.

   ```sql
   BEGIN READ ONLY;

   SELECT u.role, count(*) AS accounts_without_a_real_name
   FROM users u
   WHERE u.name IS NULL OR btrim(u.name) = ''
      OR (btrim(u.name) ~ '^[0-9[:space:]+()-]+$' AND length(regexp_replace(u.name, '[^0-9]', '', 'g')) >= 9)
   GROUP BY u.role
   ORDER BY u.role;

   SELECT count(*) AS staff_named_by_phone
   FROM employees e
   WHERE (btrim(e.full_name) ~ '^[0-9[:space:]+()-]+$' AND length(regexp_replace(e.full_name, '[^0-9]', '', 'g')) >= 9);

   -- C7. Cow-day-session slots with more than one milk record, by farm (the farm day as the app
   -- counts it: Africa/Nairobi).
   SELECT tenant_id, count(*) AS slots_with_duplicates, sum(records) AS records_in_them
   FROM (
     SELECT tenant_id, cow_id, CAST(timezone('Africa/Nairobi', "timestamp") AS DATE) AS day,
            lower(btrim(session)) AS session, count(*) AS records
     FROM milk_logs
     GROUP BY 1, 2, 3, 4
     HAVING count(*) > 1
   ) slots
   GROUP BY tenant_id
   ORDER BY tenant_id;

   ROLLBACK;
   ```

2. Deploy. The log must show `Running upgrade s1d2e3f4a5b6 -> t2e3f4a5b6c7` (adds the nullable
   column `farms.milking_sessions`; no rows change, so every farm keeps the default Morning and
   Evening until its owner changes it in settings). No new environment variables.

3. [once] Read-only, to tell the frontend what changes: legacy buyers whose
   `outstanding_balance_kes` in the buyer performance report changes (it was the sales' full
   amount; it is now what the ledger still owes). Ids only, no names.

   ```sql
   BEGIN READ ONLY;

   SELECT b.tenant_id, b.id AS buyer_id,
          coalesce(sum(s.total_cost), 0) AS before_kes,
          coalesce(sum(CASE WHEN s.payment_status = 'PAID' THEN 0 ELSE s.total_cost - s.amount_paid END), 0) AS after_kes
   FROM buyers b
   LEFT JOIN sales_ledger s ON s.buyer_id = b.id AND s.tenant_id = b.tenant_id
   WHERE NOT EXISTS (SELECT 1 FROM customers c WHERE c.id = b.id AND c.tenant_id = b.tenant_id)
   GROUP BY b.tenant_id, b.id
   HAVING coalesce(sum(s.total_cost), 0)
          <> coalesce(sum(CASE WHEN s.payment_status = 'PAID' THEN 0 ELSE s.total_cost - s.amount_paid END), 0)
   ORDER BY b.tenant_id, b.id;

   ROLLBACK;
   ```
4. [once] Tell the frontend the changes in
   [contracts/frontend-impact-phase-1.md](contracts/frontend-impact-phase-1.md) (Phase 1c): the
   register form must send `full_name`, and names can now be `null`.

## Phase 1d — backend requests, batch 2

No migrations and no new environment variables.

1. [once] Read-only, before or after deploying: accounts whose stored `page_access` the app cannot
   read. Until now their sign-in was a 500; from this phase they sign in with no pages (and the
   log has one warning naming the user id). Expect no rows; give each listed account its pages
   again in the staff screen. Ids and roles only.

   ```sql
   BEGIN READ ONLY;

   SELECT u.id AS user_id, u.role
   FROM users u
   WHERE u.page_access IS NOT NULL
     AND (json_typeof(u.page_access::json) NOT IN ('array', 'null')
          OR EXISTS (
            SELECT 1
            FROM json_array_elements(CASE WHEN json_typeof(u.page_access::json) = 'array'
                                          THEN u.page_access::json ELSE '[]'::json END) AS e(value)
            WHERE json_typeof(e.value) <> 'string'
               OR e.value #>> '{}' NOT IN ('breeding', 'customers', 'dashboard', 'feed', 'feeding', 'finance', 'herd',
                                          'inventory', 'medical', 'member_admin', 'payroll', 'production', 'reports',
                                          'safety', 'staff', 'tasks')))
   ORDER BY u.id;

   ROLLBACK;
   ```
2. [once] Tell the frontend the changes in
   [contracts/frontend-impact-phase-1.md](contracts/frontend-impact-phase-1.md) (Phase 1d) and which
   fallbacks it can delete.

## Phase 1e — backend requests, batch 3

No migrations and no new environment variables.

1. [once] Before deploying, tell the cooperative and farm administrators what changes: a
   FARM_ADMIN can no longer create FARMER members (in a cooperative, FARMER is a farm administrator)
   or onboard a FARM_ADMIN; a cooperative FARMER can no longer onboard a FARM_ADMIN. ADMIN, a
   single-farm FARMER and the platform admin still can. A CSV row without a role is refused unless
   the import sends a default role. See docs/backlog.md (cooperative member ownership).
2. [once] Members created by CSV import with role FARMER (BR-043): **imports before Phase 1e can't
   be identified.** They wrote no audit entry, and CSV and single invites use the same invite-token
   purpose (`member_invite`), so no query is given for them. If needed, check the cooperatives'
   FARMER members by hand (check C6 counts them). From Phase 1e every import that creates members
   writes a `MEMBERS_IMPORTED` audit entry (inviter id and member ids only). This read-only query
   counts imported members per tenant and role. Ids and counts only:

   ```sql
   BEGIN READ ONLY;

   -- new_value is the Python repr {'member_ids': [1, 2]}; pull the ids out with a regex.
   SELECT a.entity_id AS tenant_id, u.role, count(*) AS members, array_agg(u.id ORDER BY u.id) AS user_ids
   FROM audit_logs a
   CROSS JOIN LATERAL regexp_matches(a.new_value, '(\d+)', 'g') AS m(id)
   JOIN users u ON u.id = m.id[1]::int AND u.tenant_id = a.entity_id
   WHERE a.action = 'MEMBERS_IMPORTED' AND a.entity_type = 'Tenant'
   GROUP BY a.entity_id, u.role
   ORDER BY a.entity_id, u.role;

   ROLLBACK;
   ```
3. [once] Tell the frontend the changes in
   [contracts/frontend-impact-phase-1.md](contracts/frontend-impact-phase-1.md) (Phase 1e) and which
   copies it can delete.

## Phase 2 — subscription core

One migration (`u3f4a5b6c7d8`, add-only: a new table `subscription_ledger_entries` with an
append-only trigger; no existing row is written). One new environment variable, which stays
**unset** in this deploy.

1. [once] Leave `SUBSCRIPTION_LAUNCH_DATE` **unset**. Unset, nothing changes for anyone: no gate,
   no status, `subscription: null` in the session. **Set it only when Phase 4 (automatic M-Pesa
   payments) is live**, because with only the CLI a READ_ONLY farm has no way to pay by itself. It is an
   ISO farm day in Africa/Nairobi (`2027-01-01`); a malformed value stops the app from starting.
2. [once] Deploy. `scripts/start_web.sh` runs `flask --app run:app db upgrade` on start; check the
   deploy log shows `u3f4a5b6c7d8`.
   Downgrade, if needed: `flask --app run:app db downgrade t2e3f4a5b6c7` drops the table and every
   entry recorded in it.
3. [each deploy] Don't change `AUTH_CODE_PEPPER` once trials are being granted. New workspaces store
   a keyed hash of the owner's phone for the one-trial-per-phone rule. A new pepper forgets every
   earlier phone (their farms keep their trials).
4. [once, before setting the launch date] Read-only check of every farm and what it would get.
   Replace `2027-01-01` with the planned launch day:
   ```sql
   BEGIN READ ONLY;
   WITH farms AS (
     SELECT t.id, t.tenant_type, (t.created_at AT TIME ZONE 'Africa/Nairobi')::date AS created_day,
            row_number() OVER (ORDER BY coalesce(t.created_at, 'epoch'), t.id) AS creation_rank,
            coalesce(g.days, 30) AS trial_days
     FROM tenants t
     LEFT JOIN subscription_ledger_entries g ON g.tenant_id = t.id AND g.kind = 'TRIAL_GRANT'
     WHERE NOT t.is_demo AND NOT t.is_platform
   ), judged AS (
     SELECT *, creation_rank <= 100
               AND coalesce(created_day, DATE '2027-01-01') < DATE '2027-01-01' + 60 AS founding
     FROM farms
   )
   SELECT id, tenant_type, created_day, creation_rank, founding, trial_days,
          greatest(coalesce(created_day, DATE '2027-01-01'), DATE '2027-01-01')
            + trial_days + CASE WHEN founding AND trial_days > 0 THEN 30 ELSE 0 END - 1 AS trial_last_day
   FROM judged ORDER BY creation_rank;
   ROLLBACK;
   ```
   Spot-check a few against the app's own answer. This only reads: `SUBSCRIPTION_LAUNCH_DATE=2027-01-01
   flask --app run:app subscription status --farm tenant_<id>` (the variable is set for that one
   command only). Farms whose `trial_days` is 0 become READ_ONLY on the launch day.
5. [once] Tell the frontend about [contracts/frontend-impact-phase-2.md](contracts/frontend-impact-phase-2.md)
   (`subscription: null` until launch; `402 SUBSCRIPTION_READ_ONLY`; `subscription.pay`).

## Phase 2b — trial at phone verification, assignable staff roles

No migration and no new environment variable. No data changes: farms that exist keep what they
have (no grant is written, moved or backfilled).

1. [once] Know the rule before setting `SUBSCRIPTION_LAUNCH_DATE`: no sign-up path (password,
   Google, a cooperative created by the platform admin) writes a trial grant any more. A farm
   created **on or after** the launch day is `NOT_STARTED` (can sign in and view, cannot change
   records: `403 SUBSCRIPTION_NOT_STARTED`) until its owner, the first account created in the
   tenant, verifies their phone by WhatsApp. That verification writes the grant: 30 days from that
   farm day, or 0 days (READ_ONLY) when the verified phone already had a trial. Farms created
   **before** the launch day keep the derived trial from the launch day and never get a grant, even
   if their owner verifies later.
2. [once] Never set `SUBSCRIPTION_LAUNCH_DATE` to a day earlier than today. Farms created between
   that day and today would count as created after the launch, and any whose owner already
   verified their phone would stay `NOT_STARTED` (verification already happened, so no grant would
   follow). If it was set to a past day anyway, or to be sure after setting it, run the backfill
   right away:
   ```
   flask --app run:app subscription backfill-trials           # dry run: counts only, writes nothing
   flask --app run:app subscription backfill-trials --apply   # writes the grants, one audit entry each
   ```
   It writes the missing grant of each farm created on or after the launch whose owner's phone is
   verified, through the same function verification uses, counting from the farm day the phone was
   verified (from today when no verification record exists; the output counts those). It skips
   farms that already have a grant, farms created before the launch, the demo and the platform,
   and is safe to run again (a second run writes nothing). It prints counts only: no phones, farms
   or names. Unset `SUBSCRIPTION_LAUNCH_DATE` refuses it.
3. [once, read-only] Count the workspaces whose owner has no phone or an unverified one (the owner
   is the first account created in the tenant; the platform and the demo are excluded). After the
   launch, those created on or after it are `NOT_STARTED` until the owner verifies:
   ```sql
   BEGIN READ ONLY;
   WITH owners AS (
     SELECT DISTINCT ON (u.tenant_id) u.tenant_id, u.phone_number, u.phone_verified
     FROM users u ORDER BY u.tenant_id, u.id
   )
   SELECT count(*) FILTER (WHERE o.phone_number IS NULL)                                  AS owner_no_phone,
          count(*) FILTER (WHERE o.phone_number IS NOT NULL AND NOT o.phone_verified)     AS owner_phone_not_verified
   FROM tenants t
   JOIN owners o ON o.tenant_id = t.id
   WHERE NOT t.is_demo AND NOT t.is_platform;
   ROLLBACK;
   ```
4. [once] Tell the frontend about the Phase 2b section of
   [contracts/frontend-impact-phase-2.md](contracts/frontend-impact-phase-2.md).

## Report exports — buyer statements and farm performance

No migration and no new environment variable.

1. [once] Install the new requirements on deploy (`pip install -r requirements.txt`): `openpyxl`
   (Excel) and `python-docx` (Word), with their dependencies `et_xmlfile` and `lxml`. PDF uses the
   WeasyPrint already installed.
2. [once] Staff see these reports only with both the reports page and the finance page (action
   `reports.financial`); farm owners and admins always do. A manager or supervisor who needs them
   must be granted the finance page by the owner.
3. [once] Tell the frontend about `GET /api/reports/buyer-statement` and
   `GET /api/reports/farm-performance` (backend-endpoint-map.md, Finance). Labels are English
   only: the backend has no stored user language yet.

## Receipt template — one customer copy (preview and PDF)

Three migrations, after Phase 4's `z8e9f0a1b2c3`: `rc01a2b3c4d5` (new nullable `farms.receipt_phone`),
`rc02b3c4d5e6` (new table `receipt_documents` and its append-only trigger),
`rc03c4d5e6f7` (removes the restyle exception from `prevent_receipt_mutation`, where that trigger
exists). No existing row changes. No new environment variable.

1. [once] `flask --app run:app db upgrade` before the new code serves traffic.
2. [once] **Re-render policy for existing receipts: none.** No stored receipt PDF is re-rendered or
   replaced, and no fingerprint changes. Receipts issued under template 3 keep their original;
   the first time one is downloaded or shared, a template-4 copy (in the language asked for) is
   made and stored in `receipt_documents` beside it. Voiding stores the voided copy at once; that
   copy is what the PDF route serves from then on. `scripts/upgrade_receipt_pdfs.py` is gone, and
   the database now refuses any rewrite of an original, even with
   `app.allow_receipt_document_restyle` set.
3. [once] Rendering uses WeasyPrint and the DejaVu Sans font, as template 3 did; nothing new to
   install. Each stored copy is about 11 KB; at most one per receipt, status and language.
4. [once] Tell the frontend: `docs/contracts/frontend-impact-receipt-template.md` (modal shows
   `GET /api/finance/receipts/<id>/preview` in a sandboxed iframe; no CSP change) and
   `docs/contracts/receipts.md` (closes BR-024: receipt statuses are exactly `ISSUED`, `VOIDED`).
5. [each deploy, until done] Kiswahili marked `# REVIEW` in `app/services/receipt_labels.py`
   needs a native speaker's check; customers see it.

## Notifications — breeding reminders, heat alerts, email

One migration: `v4a5b6c7d8e9` (new tables `notifications` and `notification_reads`; no existing
row changes). No new environment variable.

1. [once] `flask --app run:app db upgrade` before the new code serves traffic.
2. [once] **Celery must actually run in production.** render.yaml has no Celery worker, no beat
   and no Redis, so today nothing queued ever runs (this was already true of the old day-21
   reminder). Before relying on reminders, heat alerts or notification emails:
   - a Redis instance, with `CELERY_BROKER_URL` and `CELERY_RESULT_BACKEND` set on the web service
     and the worker;
   - a background worker: `celery -A celery_worker.celery worker --loglevel=info`;
   - exactly one beat process: `celery -A celery_worker.celery beat --loglevel=info` (or `-B` on a
     single worker). Beat runs `send_heat_window_notifications` daily at 06:00 Africa/Nairobi
     (`app/celery_utils.py`). Locally, docker-compose has the worker but no beat.
3. [once] New inseminations queue `send_breeding_reminder` twice (day 21 return-to-heat, day 45
   pregnancy check, 06:00 farm time). Reminders queued earlier under `send_pregnancy_check_reminder`
   still run (kept as the day-21 reminder), so don't purge the queue.
4. [once] Email: each new notification queues one `send_email_task` per recipient with an email
   address who may see its kind (`app/services/notification_audience.py`), through `app/services/email_sender.py`.
   Without `RESEND_API_KEY` and `EMAIL_FROM` the task logs and drops the message; the notification
   is unaffected either way.
5. [once] Tell the frontend: `GET /api/v1/notifications`, `PATCH /api/v1/notifications/<id>/read`,
   `PATCH /api/v1/notifications/read-all`, `GET /api/v1/breeding/heats-due` (backend-endpoint-map.md).

## Phase 4 — automatic M-Pesa payments for subscriptions

Four migrations, all add-only:

* `w5b6c7d8e9f0`: a new column `tenants.farm_code` (`MS-0001`, …), backfilled for existing tenants
  in id order, then NOT NULL and unique; a new sequence numbers new tenants.
* `x6c7d8e9f0a1`: a unique index on the ledger PAYMENT reference (a receipt credits once).
* `y7d8e9f0a1b2`: a new table `subscription_payment_requests`.
* `z8e9f0a1b2c3`: a new table `subscription_unmatched_mpesa_payments`.

New environment variables `SUBSCRIPTION_MPESA_*` (separate from the paused customer-payment
`MPESA_*`). Every Safaricom call is mocked in the tests: **the first real calls are the sandbox run
in step 4.**

1. [once, read-only, before deploying] The PAYMENT-reference index fails if a reference was recorded
   twice (the CLI has always refused that, so expect 0 rows):
   ```sql
   BEGIN READ ONLY;
   SELECT reference, count(*) FROM subscription_ledger_entries
   WHERE kind = 'PAYMENT' GROUP BY reference HAVING count(*) > 1;
   ROLLBACK;
   ```
2. [once] Daraja (developer.safaricom.co.ke): an app with **M-Pesa Express (STK push)**. Sandbox
   first, then go-live for the production shortcode. Keep the consumer key, consumer secret and
   passkey only in Render's environment, never in the repo or a chat.
3. [once] Set on the web service (and on the cron job, step 6):
   * `SUBSCRIPTION_MPESA_ENVIRONMENT`: `sandbox`, then `production` after go-live.
   * `SUBSCRIPTION_MPESA_CONSUMER_KEY`, `SUBSCRIPTION_MPESA_CONSUMER_SECRET`, `SUBSCRIPTION_MPESA_PASSKEY`.
   * `SUBSCRIPTION_MPESA_SHORTCODE`: the paybill number; for a **Buy Goods till**, the store (head
     office) number, and set `SUBSCRIPTION_MPESA_TILL_NUMBER` to the till. Till set: Buy Goods;
     unset: paybill. Nothing else changes between the two.
   * `SUBSCRIPTION_MPESA_CALLBACK_BASE_URL`: the API's public origin (`https://api.<domain>`), HTTPS.
     The server sends `<base>/api/subscription/mpesa/callback/<token>` with every push.
   * `SUBSCRIPTION_MPESA_CALLBACK_TOKEN`: a long random secret, e.g. the output of
     `python -c "import secrets; print(secrets.token_urlsafe(32))"`. A callback with any other token
     is a 404 and changes nothing. It is part of a URL, so it can appear in Render's HTTP request
     log: treat access to that log as access to the token, and rotate it (change the variable and
     redeploy) if it leaks. Payments in flight at a rotation are settled by the cron job.
   * Missing any of these: paying answers `503 MPESA_NOT_CONFIGURED`; nothing else is affected.
   * Optional: `SUBSCRIPTION_MPESA_CALLBACK_ALLOWED_IPS`, a comma-separated list of Safaricom's
     callback IPs (from Safaricom; it changes, so keep it current). Empty (the default): off. The
     check uses the client IP from `CLIENT_IP_HEADERS` (Cloudflare's headers in production); get that
     wrong and every callback is refused (the cron job still settles payments, minutes later).
4. [once] **Sandbox run**, with `SUBSCRIPTION_MPESA_ENVIRONMENT=sandbox` and Daraja's sandbox
   credentials, on a staging deploy:
   * Start a payment from the app with the sandbox test number; confirm the callback arrives and the
     payment becomes `PAID`, and that `flask --app run:app subscription status --farm tenant_<id>`
     shows the ledger PAYMENT and the new period end.
   * Confirm Daraja accepts the hyphen in the farm code (`MS-0012`) as `AccountReference`. If it
     does not, change `format_farm_code` in `app/models/tenant.py` only (and the frozen copy in
     migration `w5b6c7d8e9f0`, kept equal by `tests/test_farm_code.py`), with a migration to rewrite
     existing codes.
   * Cancel one prompt on the phone: the payment becomes `FAILED` (`result_code` 1032).
   * Start one and do not answer it: after the cron job's next run past 2 minutes it is settled by
     the STK query (usually `FAILED`, 1037 or 1032; whatever Daraja answers, it must leave `PENDING`).
5. [once] Deploy. Check the deploy log shows `w5b6c7d8e9f0`, `x6c7d8e9f0a1`, `y7d8e9f0a1b2` and `z8e9f0a1b2c3`, then
   (read-only) that every tenant has a code:
   `SELECT count(*) FROM tenants WHERE farm_code IS NULL;` (expect 0).
   Downgrade, if needed: `flask --app run:app db downgrade v4a5b6c7d8e9` drops the two tables, the index,
   the column and the sequence (payment requests, unmatched payments and farm codes are lost; ledger entries stay).
6. [once] Render → New → **Cron Job** from the same repo and environment, schedule `*/5 * * * *`,
   command `flask --app run:app subscription reconcile`. It queries every payment still `PENDING`
   2 minutes after its start, settles it, marks it `EXPIRED` after 24 hours, and prints the number of
   `AMOUNT_MISMATCH` payments and their farm codes, and of unmatched payments and their receipts
   (no phones). `--dry-run` counts without
   querying or changing anything.
7. [once] Only after a real production payment of the smallest amount has gone through end to end
   (then revoke it with `subscription revoke` and `refund-note`, or keep it as the farm's real
   payment), set `SUBSCRIPTION_LAUNCH_DATE` (see Phase 2 and Phase 2b first).
8. [once] Tell the frontend about [contracts/frontend-impact-phase-4.md](contracts/frontend-impact-phase-4.md).

## Runbook: an M-Pesa subscription payment needs a person (Phase 4)

* **AMOUNT_MISMATCH** (listed by the cron job's output and by `subscription status --farm`): the
  payer paid a different amount than asked; no time was added. Check the receipt in the M-Pesa
  portal, then either record it (`record-payment` with the receipt as `--reference`, if it covers
  the quote) or refund it and note it (`refund-note`).
* **EXPIRED** but the payer shows an M-Pesa receipt: the money arrived without a definite answer
  within 24 hours. Record it with `record-payment` and the receipt.
* **Unmatched M-Pesa payments** (listed by the cron job's output and by `subscription status`, as
  counts and receipts, no phones): a success callback that matches no payment request, e.g. the push
  timed out on the server but the payer paid anyway. Stored once per receipt (masked phone, amount,
  transaction time); no time was added. Find the farm from the M-Pesa portal (the account
  reference is its farm code), then `record-payment --reference <receipt>` (or refund it and
  `refund-note --reference <receipt>`). A receipt recorded either way drops off the list.
* A receipt recorded by hand before the callback arrives is not credited twice: the callback finds
  the reference already in the ledger.

## Customer payments and salary advances on the farm day

No migration and no new environment variable. A customer payment or salary advance dated by the
user now lands on that farm day (Africa/Nairobi) whatever the hour; before, one entered between
00:00 and 03:00 Nairobi was stored on the next day. Entries already stored are not changed.

1. [once, read-only, before deploying] In the Neon SQL editor, on the production branch:
   ```sql
   SHOW timezone;
   ```
   Record the result here: `____` (date checked: `____`). Neon's default is UTC. Since the
   farm-time audit, no farm day depends on it: every day comes from `app/utils/clock.py`, and the
   test suite runs with its database session in UTC to keep it so. Record it anyway, and don't
   change the database or role setting: nothing needs it, and it would hide a regression.

## Farm days independent of the database session's time zone (farm-time audit)

No migration and no new environment variable; the production engine is unchanged.

* The app's engine does not set the session's time zone in any environment. Only `TestConfig`
  does (`-c timezone=UTC` in `SQLALCHEMY_ENGINE_OPTIONS`, `config.py`), so tests behave like Neon.
  Production was left alone on purpose: Neon's pooled endpoint may refuse startup `options`, and
  a `SET TIME ZONE` on connect can leak between clients through the pooler. Local development
  servers still open sessions in the local database's default (Africa/Nairobi); the code no
  longer depends on it.
* API change: a ledger transaction's `date` is now the farm day (`YYYY-MM-DD`); `timestamp` is
  unchanged. The web frontend needs no change: see
  [contracts/frontend-impact-farm-time.md](contracts/frontend-impact-farm-time.md).
* Records already stored are not changed. Days that were stored as UTC midnight (calving,
  insemination and timeline events) are 03:00 Nairobi on the same date, so they read back as the
  same farm day (`tests/test_animal_events_farm_day.py`).

## Billing count: only animals on the herd register (BR-046)

No migration and no new environment variable. The tier (`active_cows` in the session payload, the
quote, the CLI status and a new M-Pesa payment request) now counts the animals on the herd register
(`Cow.in_herd`: not archived, and neither sold nor dead), calves included. Before, an animal marked
sold or dead but never archived still counted, so a farm could be quoted a higher tier. A price
already frozen on a payment request or recorded in the ledger is not changed. The "Active animals
(today)" figure of the farm performance report uses the same count.

1. [read-only, just before and again just after deploying] In the Neon SQL editor, on the
   production branch. It shows counts and tiers only (no names or phones); tiers as in
   `app/services/subscription_prices.py` (SMALL 1–10, MEDIUM 11–30, LARGE 31+):
   ```sql
   WITH counts AS (
     SELECT t.id AS tenant_id,
            count(c.id) FILTER (WHERE c.is_active) AS before_count,
            count(c.id) FILTER (WHERE c.is_active AND (c.status IS NULL OR c.status NOT IN ('Sold', 'Died'))) AS after_count
     FROM tenants t LEFT JOIN cows c ON c.tenant_id = t.id
     WHERE NOT t.is_demo AND NOT t.is_platform
     GROUP BY t.id),
   tiers AS (
     SELECT tenant_id, before_count, after_count,
            CASE WHEN before_count <= 10 THEN 'SMALL' WHEN before_count <= 30 THEN 'MEDIUM' ELSE 'LARGE' END AS before_tier,
            CASE WHEN after_count <= 10 THEN 'SMALL' WHEN after_count <= 30 THEN 'MEDIUM' ELSE 'LARGE' END AS after_tier
     FROM counts)
   SELECT tenant_id, before_count, after_count, before_tier, after_tier
   FROM tiers WHERE before_tier <> after_tier ORDER BY tenant_id;
   ```
   Record the number of farms whose tier changes here: `____` (date checked: `____`). Only lower
   tiers are expected (`after_count` is never above `before_count`). After deploying, check one of
   them: the CLI `flask subscription status --farm tenant_<id>` shows `active_cows` equal to
   `after_count`.

## No personal data in rate-limit and database-error logs

* Before deploying ratelimit-log-pii: confirm `AUTH_CODE_PEPPER` is set and non-empty on Render.
  If it was empty, deploying makes every login fail with 500 (`hash_secret` now refuses an empty
  pepper). Setting a new pepper invalidates these stored hashes; plan for that:
  * `user_mfa_recovery_codes.code_hash`: every unused MFA recovery code stops working (kept until
    used or replaced); users with two-factor sign-in need new codes.
  * `subscription_ledger_entries.trial_phone_hash`: phones that already had a trial are no longer
    recognised (kept for good), so the same phone can get a second trial.
  * `verification_challenges.secret_hash`: open phone-verification, password-reset and
    email-verification challenges fail (they expire after `AUTH_CHALLENGE_TTL_SECONDS`, 10 minutes
    by default); users request a new one.
  * `subscription_payment_requests.phone_hash`: no longer matches the same phone (kept with the
    request; nothing reads it today).
  * Rate-limit keys in Redis: counters restart (at most one window: 15 minutes for login, 1 hour
    for recovery).
* Check whether `SENTRY_DSN` is set on Render; if so, the Sentry DETAIL redaction in
  docs/backlog.md becomes urgent.

No migration and no new environment variable. The login, password-recovery and phone-verification
rate limits now key their buckets on a keyed hash of the phone, email or username
(`app/utils/rate_limiting.py`, HMAC with the existing `AUTH_CODE_PEPPER`), so the contact is in
neither the limiter's Redis keys nor its breach log line. Limits, windows and the 429 response are
unchanged. Database errors are logged without their bound values (`hide_parameters`, `config.py`)
and without PostgreSQL's `DETAIL:` text (`app/utils/masking.py`).

* Render logs before this fix may contain phone numbers in rate-limit lines: check retention and
  purge if possible.
* Render logs before this fix may contain phone numbers, emails and database parameter values:
  check retention and purge if possible.
* Redis still holds the old rate-limit keys with the plain phone or email until their window ends;
  they expire on their own within an hour of deploying (the longest window is recovery's 1 hour).
  At deploy, counters already running start over once under the new keys.
* Changing `AUTH_CODE_PEPPER` also restarts these rate-limit counters (and invalidates stored codes).

## Demo start: no first-visit error, no first-visit wait

No migration. Two optional environment variables; leave both unset to use the defaults.

* `pool_pre_ping` (`config.py`, `DATABASE_POOL_PRE_PING`, default `true`): a connection Neon closed
  while idle is replaced before use. Until now the first request after a quiet spell (demo start,
  login, any page) could answer 500.
* `pool_recycle` (`config.py`, `DATABASE_POOL_RECYCLE_SECONDS`, default `240`): a pooled connection
  older than 4 minutes is replaced, before Neon's 5-minute auto-suspend closes it.
1. [once] Create the cron service `maziwa-job-refresh-demo-data` (Render → New → Cron Job, with the
   settings in `render.yaml`): schedule `5 21 * * *` (UTC, 00:05 EAT), start command
   `flask --app run:app jobs run refresh-demo-data`, same region and the same five variables as the
   purge job. **Cron services are billed separately.** Without it the demo still works, but the
   first visitor of each day waits for the rebuild.
2. [once] Trigger it once by hand. Its log ends with
   `{"job": "refresh-demo-data", "status": "succeeded", ...}`.

## The demo farm shows the new features

No migration of its own and no new setting; it needs the migrations of the features it shows, which the deploy runs.

1. [once, after deploying] Render Shell: `flask --app run:app demo seed`. A deploy alone does not
   rebuild an existing demo (`--if-missing`), so without this the old farm stays until the next
   `refresh-demo-data` run, or the first visitor of the next day. It touches only the demo workspace,
   and visitors keep seeing the old farm until the new one is complete.
2. [check] `python scripts/repair_cow_statuses.py --tenant <demo tenant id>` answers `0 finding(s)`.
3. [check] The cron service `maziwa-job-refresh-demo-data` exists (above). The rebuild now makes about
   2,100 database round trips. Without the cron job it runs inside the first visitor's request, which
   gunicorn stops after 30 seconds (its default).

## Milking status and breeding status are separate

No migration and no new setting. After the deploy, correct the saved statuses older versions left behind:

1. [once] `python scripts/repair_cow_statuses.py` lists the proposals and writes nothing. It prints the
   database host first: check it.
2. [once] Confirm the cows with the farm, then `python scripts/repair_cow_statuses.py --apply --cows 42,44`.
   Findings marked DECIDE are never written: set those in the app.
3. [once] Tell the frontend about [animal-status.md](contracts/animal-status.md).

Until a cow saved as "Pregnant" is corrected, her `milking_status` is null: she is not on the batch milking
list, and milk can still be recorded for her one by one.

## One milk record per cow, date and session

No migration and no new setting. The service refuses new duplicates; older ones stay until a person decides.

1. [once] Check that every client sends `milking_date`: recording milk without it now answers 400
   (`fields.milking_date`: `required`).
2. [once] `python scripts/list_duplicate_milk.py` lists cows with more than one record for a session. It is
   read-only and prints the database host first: check it. The farm decides which record is right.

A unique rule in the database is not added yet. Before adding one: this change is live; the list above is
empty; every session name has one spelling (a check constraint, or the index on `lower(trim(session))`). Then
create a unique index CONCURRENTLY on tenant, cow, session and the farm-local date (the expression
`ix_milk_logs_tenant_local_date` uses), and answer its violation with `DUPLICATE_MILK_ENTRY`.

## Add Cow, last calving date and undoing a calving

1. [once] Migration `ca01b2c3d4e5`: adds `cows.has_calved`, `lactation_cycles.is_undone` and the table
   `calving_records`. It only adds, and fills nothing in. Run it before the new code serves requests: without the
   columns every animal page fails.
2. Calvings saved before the deploy can be undone too, but the farmer must say what her milking status was.
3. Farm hands and vets have the herd page by default, so they may archive animals. Remove the page from an account
   to prevent it. Undoing a calving has its own permission (next section).

## Undo permission and bulk deliveries

1. [once] Migration `ca03d4e5f6a7`: adds `users.can_undo_calvings`, false for everyone. Run it before the new code
   serves requests: without the column nobody can sign in.
2. [once] After the deploy only the farm owner can undo a calving, farm admins included. Owners give it to others in
   the Staff Registry. Who changed it and when is in `audit_logs` (`STAFF_CALVING_UNDO_ACCESS`).
3. [once] Tell the frontend about [deliveries.md](contracts/deliveries.md).

## Optional name and breed, days since calving, milk dates

1. [once] Migration `ca02c3d4e5f6`: `cows.breed_status` may be null. It changes no row. Run it before the new code
   serves requests: without it, adding a cow without a breed fails. Its downgrade saves "Foundation" for cows
   without a breed.
2. [once] `GET /api/operations/semen-inventory` is now `{"items", "summary"}`. The current frontend reads both
   shapes; check any other client.
3. [once] A WhatsApp milk entry waiting for Confirm during the deploy is refused and must be started again, because
   the older version did not save its day.

## A refused request saves nothing

No migration and no setting. Until this deploy, an edit sent with an `Idempotency-Key` (the app sends one by itself)
and refused with a 4xx could still save the fields set before the refused one: animals, staff (base salary included),
vet visits, feed recipes and the user's own profile.

1. [optional] Look for old half-saved edits. Read only. It lists the refused edits; what was sent is not stored, only
   its hash, so a person has to check each record. Keys older than `IDEMPOTENCY_RETENTION_DAYS` are gone if the purge
   job runs.

   ```sql
   SELECT r.tenant_id, r.actor_id, r.request_method, r.request_path, r.response_status, r.completed_at,
          c.id AS cow_saved_by_the_refusal
   FROM idempotency_records r
   LEFT JOIN cows c ON c.tenant_id = r.tenant_id
        AND regexp_replace(r.request_path, '^.*/', '') IN (c.id::text, c.tag_number)
        AND r.request_path ~ '/(animals|herd)/[^/]+$'
        AND c.updated_at BETWEEN r.completed_at - interval '5 seconds' AND r.completed_at + interval '5 seconds'
   WHERE r.response_status BETWEEN 400 AND 499 AND r.request_method IN ('PATCH', 'PUT')
     AND r.request_path ~ '/(animals|herd|hr/staff|hr/employees|medical/records|recipes)/[^/]+$|/auth/me$'
   ORDER BY r.completed_at;
   ```

   `cow_saved_by_the_refusal` is filled when the animal was last saved at that same moment. An empty one proves
   nothing: the animal may have been edited since. The other tables have no `updated_at`. For staff, compare the
   employee with the `new_value` of their last `UPDATE_HR_STAFF` row in `audit_logs`, which only successful edits write.

## Drying reminders, and null where nothing was recorded

1. [once] Migration `ca04e5f6a7b8`, before the new code serves requests: without its columns no animal and no farm can be
   read. Every farm gets `days_to_dry_before_calving` = 60. No cow changes. Its downgrade deletes the drying reminders, the
   planned dates and the "still milking" answers.
2. [once] New Render cron job `maziwa-job-send-drying-reminders` (render.yaml): `flask --app run:app jobs run
   send-drying-reminders`, daily 03:00 UTC (06:00 Nairobi). It needs no worker and no Redis. **Render bills each cron service
   separately.** Without it everything works except the reminders. Every run is in `job_runs`; `failed` in its summary
   counts farms whose reminder failed (see the log).
3. [once] What farms get on the first run: at most one notification each, listing the cows already within 14 days of their
   date, due or overdue. Farms with none get nothing. To see how many overdue cows there are before that, open
   `GET /api/herd/drying` as a farm, or read the summary of the first run.
4. [once] Channels: the in-app notifications list. The email copy goes out only with the Celery worker and Redis of
   "Notifications" above, which production does not have; without them it is logged as not queued and the job
   carries on. No WhatsApp and no SMS.
5. [once] Farm hands with the herd page can now open the notifications, and see drying reminders only.
6. [once] Tell the frontend before this deploy. A calving without `delivery_outcome` is now refused, and milk figures can be
   null ([animal-status.md](contracts/animal-status.md), "Drying" to "Recording a calving").
7. [optional] Count the health records that carry the name the form filled in by itself. Read only; nothing is changed.

   ```sql
   SELECT count(*) AS visits, count(DISTINCT tenant_id) AS farms FROM vet_visits WHERE remarks ILIKE '%Dr. A. Njoroge%';
   ```

## Runbook: record a subscription payment, comp or refund (Phase 2)

Render → the web service → Shell (there is no HTTP route). Every command shows the change and asks
first; add `--dry-run` to only see it. Each writes one ledger entry and one audit row. Entries are
never edited: correct one with `revoke` (a comp, or a payment recorded by mistake) or `refund-note`.

```
flask --app run:app subscription status --farm tenant_12
flask --app run:app subscription record-payment --farm tenant_12 --amount 15000 --months 12 --reference SK12AB34CD [--paid-on 2027-02-01]
flask --app run:app subscription comp --farm tenant_12 --days 30 --reason "<why, 10+ characters>"
flask --app run:app subscription revoke --entry 41 --reason "<why>"
flask --app run:app subscription refund-note --farm tenant_12 --amount 500 --reference <ref> --reason "<why>"
```

`record-payment` refuses an amount below the quote (tier from today's active cows, the founding
lock applied) and a reference already recorded; anything above the quote becomes credit.

## Runbook: the platform admin lost their password (Phase 1b)

1. Render → the web service → Shell (never over HTTP; there is no route for this).
2. `flask --app run:app platform reset-password --reason "<who asked, and why>" --dry-run` to see
   the plan, then the same command without `--dry-run`.
3. Type the new password twice at the hidden prompt (the password policy applies), then confirm.
4. Every session of the account ends. Sign in with the new password; two-factor authentication
   is unchanged, so enter the authenticator code as usual.
5. If the authenticator is lost too, also run `flask --app run:app platform reset-2fa` (Phase 0A).
