# Production checklist

Every manual production step, in deploy order, for each phase. All steps are done by a
person with access to Render and Neon; the code never connects to production. Keep this file
current: each phase adds its steps here.

Conventions: **[once]** a one-time step; **[each deploy]** repeated on every deploy.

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

## Runbook: the platform admin lost their password (Phase 1b)

1. Render → the web service → Shell (never over HTTP; there is no route for this).
2. `flask --app run:app platform reset-password --reason "<who asked, and why>" --dry-run` to see
   the plan, then the same command without `--dry-run`.
3. Type the new password twice at the hidden prompt (the password policy applies), then confirm.
4. Every session of the account ends. Sign in with the new password; two-factor authentication
   is unchanged, so enter the authenticator code as usual.
5. If the authenticator is lost too, also run `flask --app run:app platform reset-2fa` (Phase 0A).
