"""Tells each farm which cows are near or past their day to dry (DryingReminderService)."""
from __future__ import annotations

from datetime import datetime

from app.jobs import Job, register
from app.services.drying_reminder_service import DryingReminderService
from app.utils.clock import to_farm_date

NAME = 'send-drying-reminders'


def run(now: datetime) -> dict:
    return DryingReminderService.notify_all_farms(to_farm_date(now))


register(Job(
    name=NAME,
    description='Send each farm at most one drying reminder a day, listing its cows. Never changes a cow.',
    schedule='daily 03:00 UTC (06:00 EAT)',
    run=run,
))
