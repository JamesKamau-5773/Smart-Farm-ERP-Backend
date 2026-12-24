from __future__ import annotations

from datetime import date
from typing import Optional

from sqlalchemy import and_, func

from app import db
from app.models.calving import CalvingRecord
from app.models.livestock import Cow, LactationCycle


class LactationCycleRepository:
    """The one way to read a cow's lactation cycles: those of an undone calving never count."""

    @staticmethod
    def counted(cow_id: int):
        return LactationCycle.query.filter_by(cow_id=cow_id, is_undone=False)

    @classmethod
    def latest(cls, cow_id: int) -> Optional[LactationCycle]:
        return cls.counted(cow_id).order_by(
            LactationCycle.actual_calving_date.desc().nullslast(), LactationCycle.cycle_number.desc()).first()

    @staticmethod
    def latest_calving_on_farm(tenant_id: int) -> Optional[date]:
        """The rule of MilkingStatusService.last_calving_date, for the whole farm at once."""
        return db.session.query(
            func.max(func.coalesce(Cow.last_calving_date, LactationCycle.actual_calving_date))
        ).outerjoin(LactationCycle, and_(LactationCycle.cow_id == Cow.id, LactationCycle.is_undone.is_(False))
                    ).filter(Cow.tenant_id == tenant_id).scalar()

    @classmethod
    def active(cls, cow_id: int) -> Optional[LactationCycle]:
        return cls.counted(cow_id).filter_by(is_active=True).order_by(LactationCycle.id.desc()).first()

    @classmethod
    def of_calving(cls, cow_id: int, day: date, record: Optional[CalvingRecord]) -> Optional[LactationCycle]:
        """The cycle a calving started: as recorded, or (older calvings) her latest one from that day."""
        cycles = cls.counted(cow_id)
        if record is not None and record.state_saved:
            return cycles.filter(LactationCycle.id == record.lactation_cycle_id).first()
        return cycles.filter(LactationCycle.actual_calving_date == day).order_by(LactationCycle.id.desc()).first()
