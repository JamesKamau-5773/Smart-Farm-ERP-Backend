"""Predicted heat windows across the herd, and the daily heat alerts.

A cow's next window comes from her latest breeding event, through ReproductionService:
- an insemination still Pending: the return-to-heat window after it (get_next_heat_window), and no
  later one: from then on the pregnancy check reminder covers her;
- otherwise the latest observed heat, or a Failed insemination: the window after it, moved forward
  one cycle at a time (each predicted heat is the middle of its window) until it has not ended.
Cows that are confirmed pregnant (the cow's pregnancy status, or her latest insemination marked
Pregnant), that calved since their last heat, that are sold, dead or inactive, or that have no heat
or insemination recorded, get no prediction.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

from sqlalchemy import func, or_, select

from app import db
from app.models.enums import CowStatus
from app.models.livestock import BreedingLog, Cow, HeatObservation
from app.models.notification import NotificationKind
from app.models.tenant import Tenant
from app.services.notification_service import NotificationService
from app.services.reproduction_service import ReproductionService
from app.utils.clock import farm_today, local_date_sql

DEFAULT_DAYS = 7
MAX_DAYS = 30
PREGNANT_STATUSES = ('pregnant', 'confirmed pregnant', 'in-calf', 'in calf')
FAILED = 'Failed'


@dataclass(frozen=True)
class HeatWindow:
    cow_id: int
    name: Optional[str]
    tag_number: str
    window_start: date
    window_end: date
    basis: str  # 'heat_observation' or 'insemination'

    def as_dict(self, today: date) -> dict:
        return {
            'cow_id': self.cow_id, 'name': self.name, 'tag_number': self.tag_number,
            'window_start': self.window_start.isoformat(), 'window_end': self.window_end.isoformat(),
            'days_until_start': (self.window_start - today).days,
            'is_open': self.window_start <= today <= self.window_end,
            'basis': self.basis,
        }


def predict_window(heat_date: Optional[date], ai_date: Optional[date], ai_status: Optional[str],
                   today: date) -> Optional[tuple[date, date, str]]:
    """(window start, window end, basis) of the cow's next heat that has not ended, or None."""
    if ai_date is not None and (heat_date is None or ai_date >= heat_date):
        if ai_status == ReproductionService.OUTCOME_PENDING:
            start, end = ReproductionService.get_next_heat_window(ai_date)
            return (start, end, 'insemination') if end >= today else None
        if ai_status != FAILED:  # Pregnant or Calved: no cycle to predict until a heat is seen
            return None
        base, basis = ai_date, 'insemination'
    elif heat_date is not None:
        base, basis = heat_date, 'heat_observation'
    else:
        return None
    start, end = ReproductionService.get_next_heat_window(base)
    while end < today:
        predicted_heat = start + timedelta(days=(end - start).days // 2)
        start, end = ReproductionService.get_next_heat_window(predicted_heat)
    return start, end, basis


def parse_days(raw) -> int:
    from app.utils.api_errors import ApiError, ErrorCode

    if raw in (None, ''):
        return DEFAULT_DAYS
    try:
        days = int(raw)
    except (TypeError, ValueError):
        days = -1
    if not 1 <= days <= MAX_DAYS:
        raise ApiError(ErrorCode.VALIDATION_ERROR, f'days must be a whole number from 1 to {MAX_DAYS}.',
                       fields={'days': 'invalid'})
    return days


class HeatAlertService:
    @staticmethod
    def windows(tenant_id: int, today: date) -> list[HeatWindow]:
        """Every eligible cow's next heat window that has not ended, in three queries."""
        heat_day = local_date_sql(HeatObservation.observed_at)
        latest_heat = select(HeatObservation.cow_id, func.max(heat_day).label('heat_date')).where(
            HeatObservation.tenant_id == tenant_id,
        ).group_by(HeatObservation.cow_id).subquery()
        latest_log = select(BreedingLog.cow_id, BreedingLog.insemination_date, BreedingLog.status).where(
            BreedingLog.tenant_id == tenant_id,
        ).distinct(BreedingLog.cow_id).order_by(
            BreedingLog.cow_id, BreedingLog.insemination_date.desc(), BreedingLog.id.desc(),
        ).subquery()
        rows = db.session.query(
            Cow.id, Cow.name, Cow.tag_number, latest_heat.c.heat_date,
            latest_log.c.insemination_date, latest_log.c.status,
        ).outerjoin(latest_heat, latest_heat.c.cow_id == Cow.id).outerjoin(
            latest_log, latest_log.c.cow_id == Cow.id,
        ).filter(
            Cow.tenant_id == tenant_id,
            Cow.is_active.is_(True),
            or_(Cow.status.is_(None), Cow.status.notin_((CowStatus.SOLD.value, CowStatus.DIED.value))),
            func.lower(func.coalesce(Cow.pregnancy_status, '')).notin_(PREGNANT_STATUSES),
            or_(latest_heat.c.heat_date.isnot(None), latest_log.c.insemination_date.isnot(None)),
        ).all()
        windows = []
        for cow_id, name, tag, heat_date, ai_date, ai_status in rows:
            predicted = predict_window(heat_date, ai_date, ai_status, today)
            if predicted is not None:
                windows.append(HeatWindow(cow_id, name, tag, *predicted))
        return sorted(windows, key=lambda w: (w.window_start, w.tag_number))

    @classmethod
    def heats_due(cls, tenant_id: int, days: int, today: Optional[date] = None) -> dict:
        """Cows whose predicted window is open now or opens within the next ``days`` days."""
        today = today or farm_today()
        horizon = today + timedelta(days=days)
        due = [w for w in cls.windows(tenant_id, today) if w.window_start <= horizon]
        return {'as_of': today.isoformat(), 'days': days, 'count': len(due),
                'items': [window.as_dict(today) for window in due]}

    @classmethod
    def notify(cls, tenant_id: int, today: date) -> dict:
        """Notifications for windows opening today and tomorrow (once per cow, kind and window)."""
        created = {NotificationKind.HEAT_WINDOW_OPENS_TODAY: 0, NotificationKind.HEAT_WINDOW_OPENS_TOMORROW: 0}
        for window in cls.windows(tenant_id, today):
            if window.window_start == today:
                kind = NotificationKind.HEAT_WINDOW_OPENS_TODAY
            elif window.window_start == today + timedelta(days=1):
                kind = NotificationKind.HEAT_WINDOW_OPENS_TOMORROW
            else:
                continue
            english, kiswahili = MESSAGES[kind]
            words = {'cow': window.name or window.tag_number,
                     'start': window.window_start.strftime('%d %b'), 'end': window.window_end.strftime('%d %b %Y')}
            if NotificationService.create_once(
                tenant_id=tenant_id, kind=kind, subject_id=window.cow_id, cow_id=window.cow_id,
                due_date=window.window_start, message_en=english.format(**words), message_sw=kiswahili.format(**words),
            ) is not None:
                created[kind] += 1
        return created

    @classmethod
    def notify_all_farms(cls, today: Optional[date] = None) -> dict:
        """The daily run: every farm except the demo and the platform."""
        today = today or farm_today()
        tenant_ids = [row.id for row in Tenant.query.filter(
            Tenant.is_demo.is_(False), Tenant.is_platform.is_(False)).with_entities(Tenant.id).all()]
        totals = {'farms': len(tenant_ids), 'created': 0}
        for tenant_id in tenant_ids:
            totals['created'] += sum(cls.notify(tenant_id, today).values())
        return totals


MESSAGES = {
    NotificationKind.HEAT_WINDOW_OPENS_TOMORROW: (
        '{cow} is expected to come on heat tomorrow ({start} to {end}). Watch her closely and plan AI.',
        '{cow} anatarajiwa kuingia kwenye joto kesho ({start} hadi {end}). Mwangalie kwa makini na upange kupandisha (AI).',
    ),
    NotificationKind.HEAT_WINDOW_OPENS_TODAY: (
        "{cow}'s heat window opens today ({start} to {end}). Watch for signs of heat and plan AI.",
        'Kipindi cha joto cha {cow} kinaanza leo ({start} hadi {end}). Angalia dalili za joto na upange kupandisha (AI).',
    ),
}
