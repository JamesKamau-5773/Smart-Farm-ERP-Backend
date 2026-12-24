"""Rebuilds the public demo farm for the new farm day, just after midnight.

The demo's dates are relative to the day it was generated. Without this job the first visitor of
the day waits for the rebuild (DemoSessionService), which stays as the fallback for a missed run.
"""
from __future__ import annotations

from datetime import datetime

from app.jobs import Job, register
from app.services.demo_seed_service import DemoSeedService
from app.utils.clock import farm_timezone

NAME = 'refresh-demo-data'


def run(now: datetime) -> dict:
    day = now.astimezone(farm_timezone()).date()
    return {'refreshed': DemoSeedService.refresh_if_stale(day), 'day': day.isoformat()}


register(Job(
    name=NAME,
    description='Rebuild the public demo farm with dates relative to the new day.',
    schedule='daily 21:05 UTC (00:05 EAT)',
    run=run,
))
