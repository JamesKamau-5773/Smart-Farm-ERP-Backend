"""Scheduled jobs: registry, advisory lock, job_runs records, and the idempotency cleanup job."""
import json
from datetime import datetime, timedelta, timezone
from unittest import mock

from sqlalchemy import text

from app import db
from app.jobs import Job, UnknownJob, all_jobs, get_job, register
from app.jobs import _REGISTRY
from app.jobs.runner import _LOCK_NAMESPACE, _lock_key, run_job
from app.models.idempotency import IdempotencyRecord
from app.models.job_run import JobRun, JobRunStatus
from tests.base import BaseTestCase

NOW = datetime(2026, 11, 24, 0, 15, tzinfo=timezone.utc)
PURGE = 'purge-idempotency-records'


class JobsTestCase(BaseTestCase):

    def _record(self, key, created_at):
        db.session.add(IdempotencyRecord(
            tenant_id=self.tenant.id, actor_id='1', idempotency_key=key, request_method='POST',
            request_path='/api/x', request_hash='h' * 64, status='COMPLETED', created_at=created_at,
        ))

    def test_registry_lists_the_cleanup_job(self):
        self.assertIn(PURGE, [job.name for job in all_jobs()])
        with self.assertRaises(UnknownJob):
            get_job('no-such-job')

    def test_purge_deletes_only_records_older_than_30_days(self):
        self._record('old', NOW - timedelta(days=31))
        self._record('edge', NOW - timedelta(days=29, hours=23))
        self._record('new', NOW - timedelta(hours=1))
        db.session.commit()

        run = run_job(PURGE, now=NOW)

        self.assertEqual(run.status, JobRunStatus.SUCCEEDED)
        self.assertEqual(run.summary['deleted'], 1)
        self.assertEqual(run.summary['retention_days'], 30)
        self.assertEqual(sorted(r.idempotency_key for r in IdempotencyRecord.query), ['edge', 'new'])
        recorded = db.session.get(JobRun, run.id)
        self.assertIsNotNone(recorded.finished_at)

    def test_retention_comes_from_config(self):
        import importlib

        import config as config_module

        with mock.patch.dict('os.environ', {'IDEMPOTENCY_RETENTION_DAYS': '7'}):
            self.assertEqual(importlib.reload(config_module).Config.IDEMPOTENCY_RETENTION_DAYS, 7)
        importlib.reload(config_module)

        self._record('eight-days', NOW - timedelta(days=8))
        self._record('six-days', NOW - timedelta(days=6))
        db.session.commit()
        self.app.config['IDEMPOTENCY_RETENTION_DAYS'] = 7

        run = run_job(PURGE, now=NOW)

        self.assertEqual(run.summary['retention_days'], 7)
        self.assertEqual([r.idempotency_key for r in IdempotencyRecord.query], ['six-days'])

    def test_purge_works_in_batches(self):
        for index in range(5):
            self._record(f'old-{index}', NOW - timedelta(days=40))
        db.session.commit()
        from app.services.idempotency_service import IdempotencyService

        self.assertEqual(IdempotencyService.purge_created_before(NOW - timedelta(days=30), batch_size=2), 5)
        self.assertEqual(IdempotencyRecord.query.count(), 0)

    def test_a_failing_job_is_recorded_not_swallowed(self):
        def explode(_now):
            raise RuntimeError('disk full')

        register(Job(name='test-explodes', description='test', schedule='never', run=explode))
        try:
            run = run_job('test-explodes', now=NOW)
        finally:
            _REGISTRY.pop('test-explodes', None)
        self.assertEqual(run.status, JobRunStatus.FAILED)
        self.assertEqual(run.error, 'RuntimeError: disk full')

    def test_a_second_concurrent_run_is_skipped(self):
        with db.engine.connect() as other:
            other.execute(text('SELECT pg_advisory_lock(:n, :k)'), {'n': _LOCK_NAMESPACE, 'k': _lock_key(PURGE)})
            other.commit()
            try:
                run = run_job(PURGE, now=NOW)
            finally:
                other.execute(text('SELECT pg_advisory_unlock(:n, :k)'), {'n': _LOCK_NAMESPACE, 'k': _lock_key(PURGE)})
                other.commit()
        self.assertEqual(run.status, JobRunStatus.SKIPPED)
        # The lock is released afterwards: the next run goes ahead.
        self.assertEqual(run_job(PURGE, now=NOW).status, JobRunStatus.SUCCEEDED)

    def test_cli_runs_a_job_and_reports_json(self):
        result = self.app.test_cli_runner().invoke(args=['jobs', 'run', PURGE])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(json.loads(result.output)['status'], JobRunStatus.SUCCEEDED)
        listing = self.app.test_cli_runner().invoke(args=['jobs', 'list'])
        self.assertIn(PURGE, listing.output)

    def test_cli_exits_non_zero_when_the_job_fails(self):
        with mock.patch('app.jobs.idempotency_cleanup.IdempotencyService.purge_created_before',
                        side_effect=RuntimeError('boom')):
            result = self.app.test_cli_runner().invoke(args=['jobs', 'run', PURGE])
        self.assertEqual(result.exit_code, 1)
        self.assertEqual(JobRun.query.filter_by(status=JobRunStatus.FAILED).count(), 1)
