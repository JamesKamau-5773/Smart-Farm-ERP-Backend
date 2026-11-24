"""Deletes idempotency records older than the retention period (default 30 days).

Records exist so an offline phone that replays a queued write does not record it twice. The
retention must outlast any realistic offline period: a replay that arrives after its record is
gone would be applied again.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from flask import current_app

from app.jobs import Job, register
from app.services.idempotency_service import IdempotencyService

NAME = 'purge-idempotency-records'
DEFAULT_RETENTION_DAYS = 30


def run(now: datetime) -> dict:
    retention_days = int(current_app.config.get('IDEMPOTENCY_RETENTION_DAYS') or DEFAULT_RETENTION_DAYS)
    cutoff = now - timedelta(days=retention_days)
    deleted = IdempotencyService.purge_created_before(cutoff)
    return {'deleted': deleted, 'retention_days': retention_days, 'cutoff': cutoff.isoformat()}


register(Job(
    name=NAME,
    description='Delete idempotency records older than IDEMPOTENCY_RETENTION_DAYS (default 30).',
    schedule='daily 00:15 UTC (03:15 EAT)',
    run=run,
))
