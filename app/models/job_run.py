"""One row per run of a scheduled job (app/jobs)."""
from app import db
from app.utils.clock import utc_now


class JobRunStatus:
    RUNNING = 'running'
    SUCCEEDED = 'succeeded'
    FAILED = 'failed'
    SKIPPED = 'skipped'  # Another run of the same job held the lock.

    ALL = (RUNNING, SUCCEEDED, FAILED, SKIPPED)


class JobRun(db.Model):
    __tablename__ = 'job_runs'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    started_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)
    finished_at = db.Column(db.DateTime(timezone=True), nullable=True)
    status = db.Column(db.String(20), nullable=False, default=JobRunStatus.RUNNING)
    # What the job did, e.g. {"deleted": 120}. Never personal data.
    summary = db.Column(db.JSON, nullable=True)
    # Exception type and message only; no tracebacks or request data.
    error = db.Column(db.Text, nullable=True)

    __table_args__ = (
        db.Index('ix_job_runs_name_started_at', 'name', 'started_at'),
        db.CheckConstraint(
            "status IN ('running', 'succeeded', 'failed', 'skipped')", name='ck_job_runs_status',
        ),
    )
