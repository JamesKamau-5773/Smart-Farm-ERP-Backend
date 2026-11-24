# CI requirements for the backend test suite

What a CI job needs to run the backend tests. This file only describes requirements; the
workflow itself (under `.github/`) is created and maintained separately.

## Versions

| Component | Version | Why |
|---|---|---|
| Python | 3.13 | `Dockerfile` (`python:3.13`) and local development (3.13.5). |
| PostgreSQL | 16 | `docker-compose.yml` (`postgres:16-alpine`). Match production's major version (check it in the Neon console) if it differs. The tests use PostgreSQL-only features (partial unique indexes, `timezone()`, advisory locks), so SQLite cannot replace it. |
| Redis | **not needed** | Tests use in-memory rate-limit storage (`RATELIMIT_STORAGE_URI = 'memory://'`), deliver email synchronously, and never start Celery. Verified by running the suite with Redis unreachable (see below). |

## Database service

Run PostgreSQL 16 as a service container, for example:

- image `postgres:16`
- `POSTGRES_USER=postgres`, `POSTGRES_PASSWORD=postgres`, `POSTGRES_DB=maziwa_test`
- port 5432 published on `localhost`
- a health check (`pg_isready`) before the tests start

The suite builds its own schema (`db.create_all()`) on the first test and empties the tables
between tests; it does not run Alembic migrations. Migrations are exercised separately (see
"Migrations" below).

### The test-database guard

`tests/__init__.py` refuses to run (before connecting) unless `TEST_DATABASE_URL`:

1. is set;
2. points at a local host: `localhost`, `127.0.0.1`, `::1`, a Unix socket, or `db`
   (the docker compose service name). Add other names with `TEST_DATABASE_LOCAL_HOSTS`,
   e.g. `TEST_DATABASE_LOCAL_HOSTS=postgres` when the service container is reached as `postgres`;
3. names a database containing `test` (e.g. `maziwa_test`);
4. is not the same database as `DATABASE_URL` (leave `DATABASE_URL` unset in CI).

## Environment variables

Only one is required; everything else has a safe test value in `TestConfig` (`config.py`).

| Variable | Value in CI | Required |
|---|---|---|
| `TEST_DATABASE_URL` | `postgresql://postgres:postgres@localhost:5432/maziwa_test` | yes |
| `APP_ENV` | `testing` | recommended (never `production`) |
| `TEST_DATABASE_LOCAL_HOSTS` | the service host name, only if it is not `localhost` | no |
| `PYTHONDONTWRITEBYTECODE` | `1` | no |

Do **not** set `RENDER` (the app refuses to start on Render-like environments without
`APP_ENV=production`), `DATABASE_URL`, or any real credentials (`GOOGLE_CLIENT_ID`,
`RESEND_API_KEY`, `CLOUDINARY_URL`, `MPESA_*`, `WHATSAPP_*`, `SENTRY_DSN`). `TestConfig` switches
external services off whatever the environment holds; tests that need one mock it.

Secrets used by the tests (`SECRET_KEY`, `JWT_SECRET_KEY`, `AUTH_CODE_PEPPER`, the MFA encryption
key) are fixed test values or generated per run inside `TestConfig`; CI provides none.

## Commands

```bash
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
python -m pytest -q tests
```

`requirements-dev.txt` holds test-only packages (e.g. `time-machine`).

Run the suite from a **git checkout**: `tests/test_no_leaked_credentials.py` lists tracked files with
`git ls-files` and fails in a plain directory export.

Expected run time: under 10 minutes on a standard runner (about 7 minutes locally under load).
The suite is not parallelised: all tests share one database.

For a JUnit report (to show failures per test in CI):

```bash
python -m pytest -q --junitxml=test-results/junit.xml tests
```

## Migrations

The unit suite does not run migrations. To check them, against a separate empty database:

```bash
DATABASE_URL=postgresql://postgres:postgres@localhost:5432/maziwa_migrations_test \
  APP_ENV=development flask --app run:app db upgrade
DATABASE_URL=... APP_ENV=development flask --app run:app db downgrade <previous revision>
DATABASE_URL=... APP_ENV=development flask --app run:app db upgrade
```

## Redis check

To confirm Redis is not needed, the suite was run with every Redis URL pointing at a closed port
(result: everything passed except the two git-dependent tests above, run outside a checkout):

```bash
REDIS_URL=redis://localhost:1/0 CELERY_BROKER_URL=redis://localhost:1/1 \
  CELERY_RESULT_BACKEND=redis://localhost:1/2 python -m pytest -q tests
```
