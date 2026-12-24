from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

from sqlalchemy import func, case
from sqlalchemy.exc import SQLAlchemyError

from app import db
from app.models.livestock import BreedingLog, Cow, HeatObservation, SemenInventory
from app.models.supply import MilkLog


class SemenInventoryRepository:
    @staticmethod
    def create(*, tenant_id: int, bull_name: str, straw_code: str, breed: str, provider: str = None, cost=None, stock_level: int = 0, traits_to_improve=None) -> SemenInventory:
        try:
            item = SemenInventory(
                tenant_id=tenant_id,
                bull_name=bull_name,
                straw_code=straw_code,
                breed=breed,
                provider=provider,
                cost=cost,
                stock_level=stock_level,
                traits_to_improve=traits_to_improve,
            )
            db.session.add(item)
            db.session.commit()
            return item
        except SQLAlchemyError:
            db.session.rollback()
            raise Exception("Failed, Database error while saving semen inventory.")

    @staticmethod
    def list_by_tenant(tenant_id: int) -> list:
        return SemenInventory.query.filter_by(tenant_id=tenant_id).order_by(SemenInventory.id.desc()).all()

    @staticmethod
    def get_by_id_for_tenant(semen_id: int, tenant_id: int) -> SemenInventory:
        return SemenInventory.query.filter_by(id=semen_id, tenant_id=tenant_id).first()

    @staticmethod
    def get_by_straw_code_for_tenant(straw_code: str, tenant_id: int) -> SemenInventory:
        return SemenInventory.query.filter_by(straw_code=straw_code, tenant_id=tenant_id).first()

    @staticmethod
    def get_by_bull_name_for_tenant(bull_name: str, tenant_id: int) -> SemenInventory:
        cleaned_name = (bull_name or "").strip()
        if not cleaned_name:
            return None
        return (
            SemenInventory.query
            .filter(SemenInventory.tenant_id == tenant_id)
            .filter(func.lower(SemenInventory.bull_name) == cleaned_name.lower())
            .first()
        )

    @staticmethod
    def save() -> None:
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            raise Exception("Failed, Database error while updating semen inventory.")


class BreedingLogRepository:
    @staticmethod
    def create(
        *,
        tenant_id: int,
        cow_id: int,
        inventory_semen_id: Optional[int],
        external_sire_code: Optional[str],
        provided_by: str,
        sire_pta_scores: Optional[dict] = None,
        insemination_date: date,
        expected_calving_date=None,
        status: str = "Pending",
    ) -> BreedingLog:
        try:
            log = BreedingLog(
                tenant_id=tenant_id,
                cow_id=cow_id,
                inventory_semen_id=inventory_semen_id,
                external_sire_code=external_sire_code,
                provided_by=provided_by,
                sire_pta_scores=sire_pta_scores,
                insemination_date=insemination_date,
                expected_calving_date=expected_calving_date,
                status=status,
            )
            db.session.add(log)
            db.session.flush()
            return log
        except SQLAlchemyError:
            db.session.rollback()
            raise Exception("Failed, Database error while saving breeding log.")

    @staticmethod
    def get_by_id_for_tenant(log_id: int, tenant_id: int) -> BreedingLog:
        return BreedingLog.query.filter_by(id=log_id, tenant_id=tenant_id).first()

    @staticmethod
    def by_ids(log_ids, tenant_id: int) -> dict:
        if not log_ids:
            return {}
        rows = BreedingLog.query.filter(BreedingLog.id.in_(log_ids), BreedingLog.tenant_id == tenant_id)
        return {row.id: row for row in rows}

    @staticmethod
    def latest_pending_on(cow_id: int, tenant_id: int, day: date) -> Optional[BreedingLog]:
        """Her latest insemination still waiting for its outcome, done on or before ``day``."""
        return (
            BreedingLog.query
            .filter_by(cow_id=cow_id, tenant_id=tenant_id, status="Pending")
            .filter(BreedingLog.insemination_date <= day)
            .order_by(BreedingLog.insemination_date.desc(), BreedingLog.id.desc())
            .first()
        )

    @staticmethod
    def get_most_recent_pregnant_for_cow(cow_id: int, tenant_id: int) -> BreedingLog:
        """Fetch the most recent breeding log with status='Pregnant' or 'Calved' for a given dam cow."""
        return (
            BreedingLog.query
            .filter(
                BreedingLog.cow_id == cow_id,
                BreedingLog.tenant_id == tenant_id,
                BreedingLog.status.in_(["Pregnant", "Calved"]),
            )
            .order_by(BreedingLog.insemination_date.desc(), BreedingLog.id.desc())
            .first()
        )

    @staticmethod
    def get_active_pregnancy_for_cow(cow_id: int, tenant_id: int) -> BreedingLog:
        """Fetch the current active 'Pregnant' breeding log for a given cow."""
        return (
            BreedingLog.query
            .filter_by(cow_id=cow_id, tenant_id=tenant_id, status="Pregnant")
            .order_by(BreedingLog.insemination_date.desc(), BreedingLog.id.desc())
            .first()
        )

    @staticmethod
    def get_most_recent_for_cow(cow_id: int, tenant_id: int) -> BreedingLog:
        """Fetch the most recent breeding log of any status for a given cow."""
        return (
            BreedingLog.query
            .filter_by(cow_id=cow_id, tenant_id=tenant_id)
            .order_by(BreedingLog.insemination_date.desc(), BreedingLog.id.desc())
            .first()
        )

    @staticmethod
    def list_by_cow(cow_id: int, tenant_id: int) -> list[BreedingLog]:
        return (
            BreedingLog.query
            .filter_by(cow_id=cow_id, tenant_id=tenant_id)
            .order_by(BreedingLog.insemination_date.desc(), BreedingLog.id.desc())
            .all()
        )

    @staticmethod
    def save() -> None:
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            raise Exception("Failed, Database error while updating breeding log.")

    @staticmethod
    def check_due_counts(tenant_id: int, today: date) -> dict:
        """Breeding logs without a recorded outcome whose return-to-heat or pregnancy check is due
        (the rule of ReproductionService.insemination_timing, counted in SQL)."""
        from app.services.reproduction_service import ReproductionService as R

        heat_from = today - timedelta(days=R.RETURN_TO_HEAT_CHECK_DAYS)
        check_from = today - timedelta(days=R.PREGNANCY_CHECK_DAYS)
        heat, check = db.session.query(
            func.count(case((BreedingLog.insemination_date.between(check_from + timedelta(days=1), heat_from), 1))),
            func.count(case((BreedingLog.insemination_date <= check_from, 1))),
        ).filter(
            BreedingLog.tenant_id == tenant_id, BreedingLog.status == R.OUTCOME_PENDING,
        ).one()
        return {'return_to_heat_check_due_count': int(heat), 'pregnancy_check_due_count': int(check)}


class HeatObservationRepository:
    @staticmethod
    def get_by_id_for_tenant(observation_id: int, tenant_id: int) -> HeatObservation:
        return HeatObservation.query.filter_by(id=observation_id, tenant_id=tenant_id).first()

    @staticmethod
    def list_by_tenant(tenant_id: int, cow_id: int | None = None) -> list[HeatObservation]:
        query = HeatObservation.query.filter_by(tenant_id=tenant_id)
        if cow_id is not None:
            query = query.filter_by(cow_id=cow_id)
        return query.order_by(HeatObservation.observed_at.desc(), HeatObservation.id.desc()).all()


class BreedingAnalyticsRepository:
    @staticmethod
    def bull_conception_summary(tenant_id: int) -> list:
        rows = (
            db.session.query(
                SemenInventory.id.label("semen_id"),
                SemenInventory.bull_name,
                SemenInventory.straw_code,
                func.count(BreedingLog.id).label("total_services"),
                func.sum(case((BreedingLog.status.in_(["Pregnant", "Calved"]), 1), else_=0)).label("pregnant_cases"),
            )
            .join(BreedingLog, BreedingLog.inventory_semen_id == SemenInventory.id)
            .filter(SemenInventory.tenant_id == tenant_id, BreedingLog.tenant_id == tenant_id)
            .group_by(SemenInventory.id, SemenInventory.bull_name, SemenInventory.straw_code)
            .all()
        )
        return rows

    @staticmethod
    def bull_avg_milk_volume(tenant_id: int, semen_id: int):
        return (
            db.session.query(func.avg(MilkLog.amount_liters))
            .join(Cow, Cow.id == MilkLog.cow_id)
            .join(BreedingLog, BreedingLog.cow_id == Cow.id)
            .filter(
                BreedingLog.tenant_id == tenant_id,
                BreedingLog.inventory_semen_id == semen_id,
                BreedingLog.status.in_(["Pregnant", "Calved"]),
            )
            .scalar()
        )

    @staticmethod
    def bull_avg_butterfat(tenant_id: int, semen_id: int):
        return (
            db.session.query(func.avg(MilkLog.butterfat_pct))
            .join(Cow, Cow.id == MilkLog.cow_id)
            .join(BreedingLog, BreedingLog.cow_id == Cow.id)
            .filter(
                BreedingLog.tenant_id == tenant_id,
                BreedingLog.inventory_semen_id == semen_id,
                BreedingLog.status.in_(["Pregnant", "Calved"]),
                MilkLog.butterfat_pct.isnot(None),
            )
            .scalar()
        )
