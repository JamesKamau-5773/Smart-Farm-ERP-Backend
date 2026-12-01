"""Runs a registered job once: lock, record, run, record the outcome."""
from __future__ import annotations

import logging
import zlib
from datetime import datetime
from typing import Optional

from sqlalchemy import text

from app import db
from app.jobs import get_job
from app.models.job_run import JobRun, JobRunStatus
from app.utils.clock import utc_now

log = logging.getLogger(__name__)

# First key of the two-key advisory lock: keeps job locks apart from any other lock in the app.
_LOCK_NAMESPACE = 0x4A0B  # "jobs"
_MAX_ERROR_LENGTH = 2000


def _lock_key(name: str) -> int:
    # A stable signed 32-bit key for the job name.
    return zlib.crc32(name.encode('utf-8')) - 2 ** 31


def run_job(name: str, *, now: Optional[datetime] = None) -> JobRun:
    """Runs the job unless another run of it holds the lock; always returns the recorded run."""
    job = get_job(name)
    now = now or utc_now()

    # The lock lives on its own connection for the whole run; the job uses the normal session.
    with db.engine.connect() as lock_connection:
        acquired = lock_connection.execute(
            text('SELECT pg_try_advisory_lock(:namespace, :key)'),
            {'namespace': _LOCK_NAMESPACE, 'key': _lock_key(name)},
        ).scalar()
        lock_connection.commit()
        if not acquired:
            run = JobRun(name=name, started_at=now, finished_at=utc_now(), status=JobRunStatus.SKIPPED,
                         summary={'reason': 'another run of this job is in progress'})
            db.session.add(run)
            db.session.commit()
            log.info('job skipped', extra={'job': name, 'job_run_id': run.id})
            return run

        try:
            run = JobRun(name=name, started_at=now, status=JobRunStatus.RUNNING)
            db.session.add(run)
            db.session.commit()
            run_id = run.id
            log.info('job started', extra={'job': name, 'job_run_id': run_id})
            try:
                summary = job.run(now)
                run = db.session.get(JobRun, run_id)
                run.status = JobRunStatus.SUCCEEDED
                run.summary = summary
            except Exception as error:  # Recorded, never swallowed silently.
                db.session.rollback()
                log.exception('job failed', extra={'job': name, 'job_run_id': run_id})
                run = db.session.get(JobRun, run_id)
                run.status = JobRunStatus.FAILED
                run.error = f'{type(error).__name__}: {error}'[:_MAX_ERROR_LENGTH]
            run.finished_at = utc_now()
            db.session.commit()
            log.info('job finished', extra={'job': name, 'job_run_id': run_id, 'status': run.status})
            return run
        finally:
            lock_connection.execute(
                text('SELECT pg_advisory_unlock(:namespace, :key)'),
                {'namespace': _LOCK_NAMESPACE, 'key': _lock_key(name)},
            )
            lock_connection.commit()
