from __future__ import annotations

from datetime import datetime
from typing import Optional

from app.models.livestock import Cow, CowStatus, LactationCycle
from app import db
from app.repositories.cow_constraints import cow_save_error
from app.utils.context import tenant_scope
from sqlalchemy import exists, func, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError



class CowRepository:
    @staticmethod
    def get_by_livestock_id(livestock_id: int, tenant_id: int | None = None) -> Cow:
        resolved_tenant_id = tenant_scope(tenant_id)
        return Cow.query.filter_by(id=livestock_id, tenant_id=resolved_tenant_id).first()

    @staticmethod
    def get_by_id(cow_id: int, tenant_id: int | None = None) -> Cow:
        return CowRepository.get_by_livestock_id(cow_id, tenant_id=tenant_id)

    @staticmethod
    def lock(cow_id: int, tenant_id: int) -> Optional[Cow]:
        """Her row, re-read and held until the transaction ends, so changes to her records take turns.
        Records that only point to her (milk, feed) are not held up."""
        return (Cow.query.filter_by(id=cow_id, tenant_id=tenant_id)
                .with_for_update(key_share=True).populate_existing().first())

    @staticmethod
    def list_hardlocked(tenant_id: int, search: str = '') -> list:
        """Cows whose milk is on hold, newest first, optionally matching a name or tag."""
        query = Cow.query.filter(Cow.is_hardlocked.is_(True), Cow.tenant_id == tenant_id)
        if search:
            like = f'%{search}%'
            query = query.filter((Cow.name.ilike(like)) | (Cow.tag_number.ilike(like)))
        return query.order_by(Cow.id.desc()).all()

    @staticmethod
    def list_possibly_in_milk(tenant_id: int) -> list[Cow]:
        """The herd without the animals that cannot be Lactating: saved as Dry, or never in a lactation.
        MilkingStatusService.in_milk_on_farm decides about the rest."""
        in_a_lactation = exists().where(LactationCycle.cow_id == Cow.id, LactationCycle.is_undone.is_(False))
        return Cow.query.filter(
            Cow.tenant_id == tenant_id, Cow.in_herd, Cow.status != CowStatus.DRY,
            or_(Cow.status == CowStatus.LACTATING, in_a_lactation),
        ).order_by(Cow.tag_number, Cow.id).all()

    @staticmethod
    def last_updated(tenant_id: int) -> Optional[datetime]:
        """When any animal of the farm last changed. Archived ones count: archiving changes the herd."""
        return db.session.query(func.max(Cow.updated_at)).filter(Cow.tenant_id == tenant_id).scalar()

    @staticmethod
    def get_by_tag(tag_number: str, tenant_id: int | None = None) -> Cow:
        resolved_tenant_id = tenant_scope(tenant_id)
        query = Cow.query.filter_by(tag_number=tag_number)
        query = query.filter_by(tenant_id=resolved_tenant_id)
        # Tag numbers should be unique per tenant, but archived duplicates can
        # linger (e.g. after a retag). Prefer the active animal when a tag
        # resolves to more than one row instead of an arbitrary DB order.
        active_match = query.filter_by(is_active=True).first()
        if active_match:
            return active_match
        return query.first()

    @staticmethod
    def get_by_name(name: str, tenant_id: int | None = None) -> Cow:
        cleaned_name = (name or "").strip()
        if not cleaned_name:
            return None

        resolved_tenant_id = tenant_scope(tenant_id)
        query = Cow.query.filter(func.lower(Cow.name) == cleaned_name.lower())
        query = query.filter(Cow.tenant_id == resolved_tenant_id)
        return query.first()

    @staticmethod
    def get_all_active_livestock(tenant_id: int | None = None) -> list:
        resolved_tenant_id = tenant_scope(tenant_id)
        query = Cow.query.filter_by(is_active=True)
        query = query.filter_by(tenant_id=resolved_tenant_id)
        return query.all()

    @staticmethod
    def get_all_active() -> list:
        return CowRepository.get_all_active_livestock()

    @staticmethod
    def create_livestock(tag_number: str, date_of_birth, name: str = None, breed_status: str | None = None, tenant_id: int | None = None, dam_id: int | None = None, sire_name: str | None = None, prepare=None) -> Cow:
        """``prepare(cow)`` fills what its owner decides (her statuses, whether she has calved) before she is saved."""
        try:
            resolved_tenant_id = tenant_scope(tenant_id)

            new_livestock = Cow(
                tenant_id=resolved_tenant_id,
                tag_number=tag_number,
                name=name,
                breed_status=breed_status,
                date_of_birth=date_of_birth,
                dam_id=dam_id,
                sire_name=sire_name,
            )
            db.session.add(new_livestock)
            if prepare is not None:
                db.session.flush()
                prepare(new_livestock)
            db.session.commit()
            return new_livestock
        except IntegrityError as e:
            db.session.rollback()
            raise cow_save_error(e)
        except SQLAlchemyError as e:
            db.session.rollback()
            raise Exception("Failed, Database error while registering cow.")

    @staticmethod
    def create_cow(tag_number: str, date_of_birth, name: str = None, breed_status: str | None = None, tenant_id: int | None = None, dam_id: int | None = None) -> Cow:
        return CowRepository.create_livestock(tag_number, date_of_birth, name=name, breed_status=breed_status, tenant_id=tenant_id, dam_id=dam_id)