"""Owner of one fact: is this animal a calf, a heifer, in milk or dry.

Nothing else derives, saves or dates a milking status. Pregnancy is a separate fact
(BreedingStatusService) and never changes this one.

* ``cows.status`` holds the saved status. Lactating and Dry stand as saved.
* Calf and Heifer follow her age, so a calf becomes a heifer without anyone editing her.
* A dry period is dated on her lactation cycle: ``drying_date`` until the next calving.
* "Pregnant" saved here by older versions says nothing about milk: the status is unknown (None)
  until someone confirms it.
* ``last_calving_date`` is the one last calving date: hers, or her latest cycle's if hers was never set. A cow stated to have calved is never a calf
  or a heifer, so without a chosen status hers is unknown too.
"""
from __future__ import annotations

from datetime import date
from typing import Optional

from dateutil.relativedelta import relativedelta

from app import db
from app.models.calving import CalvingRecord
from app.models.enums import CowStatus as RegisterStatus
from app.models.livestock import CALF_AGE_THRESHOLD_MONTHS, Cow, CowStatus, LactationCycle
from app.repositories.cow_repo import CowRepository
from app.repositories.lactation_cycle_repo import LactationCycleRepository
from app.utils.api_errors import ApiError, ErrorCode
from app.utils.clock import farm_today

LEGACY_PREGNANT = 'Pregnant'
UNKNOWN = 'Unknown'


class MilkingStatusService:
    VALUES = (CowStatus.CALF, CowStatus.HEIFER, CowStatus.LACTATING, CowStatus.DRY)
    # Other things the deprecated ``current_status`` field may still save on the register.
    LEFT_HERD = (RegisterStatus.SOLD.value, RegisterStatus.DIED.value)
    REGISTER_ONLY = (*LEFT_HERD, RegisterStatus.COW.value)

    # -- Reading ---------------------------------------------------------------------------

    @classmethod
    def compute(cls, cow: Cow) -> Optional[str]:
        """Calf, Heifer, Lactating or Dry; None while it is unknown."""
        return None if cow.status == LEGACY_PREGNANT else cls.lifecycle(cow)

    @classmethod
    def lifecycle(cls, cow: Cow) -> Optional[str]:
        """The status behind an old "Pregnant": on its own, only for the deprecated combined field."""
        if cow.status in (CowStatus.LACTATING, CowStatus.DRY):
            return cow.status
        cycle = LactationCycleRepository.latest(cow.id)
        if cycle is not None:
            # A cycle ends when it is closed or its drying-off date has passed.
            return CowStatus.DRY if cycle.is_active is False or cls._has_dried(cycle) else CowStatus.LACTATING
        return None if cow.has_calved else cls._status_for_age(cow.date_of_birth)

    @classmethod
    def in_milk_on_farm(cls, tenant_id: int) -> list[Cow]:
        """The herd's cows that are Lactating, by tag."""
        return [cow for cow in CowRepository.list_possibly_in_milk(tenant_id) if cls.compute(cow) == CowStatus.LACTATING]

    @staticmethod
    def last_calving_date(cow: Cow) -> Optional[date]:
        if cow.last_calving_date is not None:
            return cow.last_calving_date
        cycle = LactationCycleRepository.latest(cow.id)
        return cycle.actual_calving_date if cycle is not None else None

    @classmethod
    def has_calved(cls, cow: Cow) -> Optional[bool]:
        """Has she ever calved? A calving date, or being in milk or dry, says so; otherwise what was
        stated when she was added. None: nobody said."""
        if cls.last_calving_date(cow) is not None or cls.compute(cow) in (CowStatus.LACTATING, CowStatus.DRY):
            return True
        return cow.has_calved

    @classmethod
    def dry_date(cls, cow: Cow) -> Optional[date]:
        """The day a dry cow was dried off; None when she is not dry or the day is not recorded."""
        if cls.compute(cow) != CowStatus.DRY:
            return None
        cycle = LactationCycleRepository.latest(cow.id)
        return cycle.drying_date if cycle is not None and cls._has_dried(cycle) else None

    @classmethod
    def was_dry_on(cls, cow: Cow, day: date) -> bool:
        """Was she dry on that farm day? A dry cow with no recorded dry date counts as dry throughout."""
        cycles = LactationCycleRepository.counted(cow.id).all()
        calvings = {cycle.actual_calving_date for cycle in cycles} | {cow.last_calving_date}
        for cycle in cycles:
            if cycle.drying_date is None:
                continue
            next_calving = min((c for c in calvings if c and c > cycle.drying_date), default=None)
            if next_calving is not None and cycle.drying_date <= day < next_calving:
                return True
        if cls.compute(cow) != CowStatus.DRY:
            return False
        dried_on = cls.dry_date(cow)
        return dried_on is None or day >= dried_on

    # -- Saving (the caller commits) -------------------------------------------------------

    @classmethod
    def parse(cls, raw, field: str = 'milking_status') -> str:
        if raw not in cls.VALUES:
            hint = ' Pregnancy is recorded in breeding_status.' if raw == LEGACY_PREGNANT else ''
            raise ApiError(ErrorCode.VALIDATION_ERROR, f"{field} must be one of {', '.join(cls.VALUES)}.{hint}",
                           400, fields={field: 'invalid'})
        return raw

    @classmethod
    def change(cls, cow: Cow, raw, dry_date_raw=None) -> None:
        """Save the milking status someone chose. Sending back the current one changes nothing."""
        if raw == cls.compute(cow) and dry_date_raw in (None, ''):
            return
        status, dried_on = cls._check_choice(cow, raw, dry_date_raw)
        cls._save(cow, status, dried_on or farm_today())

    @classmethod
    def resolve_dry_date(cls, cow: Cow, raw) -> date:
        """The day ``change`` to Dry would save: the one given, checked, or today."""
        return cls._parse_dry_date(cow, CowStatus.DRY, raw) or farm_today()

    @classmethod
    def clear_dry_date(cls, cow: Cow) -> None:
        """A wrong dry date: she stays Dry, on a day nobody knows."""
        if cls.dry_date(cow) is not None:
            cow.status = CowStatus.DRY
            cls._forget_dry_date(LactationCycleRepository.latest(cow.id))

    @classmethod
    def change_from_combined(cls, cow: Cow, raw) -> None:
        """The deprecated ``current_status`` field, without the checks its forms can't answer."""
        if raw in cls.REGISTER_ONLY:
            cow.status, cow.planned_dry_date = raw, None
            return
        cls._save(cow, cls.parse(raw, 'current_status'), farm_today())

    @classmethod
    def set_for_new_cow(cls, cow: Cow, *, milking_status=None, combined_status=None, dry_date=None,
                        has_calved=None, last_calving_date=None) -> None:
        """What was chosen on Add Cow (``combined_status``: the deprecated ``current_status``)."""
        cls._state_calving(cow, has_calved, last_calving_date)
        if cow.has_calved is False and (milking_status or combined_status) in (CowStatus.LACTATING, CowStatus.DRY):
            raise ApiError(ErrorCode.VALIDATION_ERROR, 'A cow in milk or dry has calved. Check the milking status.',
                           400, fields={'has_calved': 'contradicts_milking_status'})
        if milking_status:
            cls._save_as_stated(cow, milking_status, dry_date)
        elif combined_status:
            cls._refuse_young_if_calved(cow, combined_status)
            cls.change_from_combined(cow, combined_status)
        elif cow.has_calved:
            cow.status = UNKNOWN

    @classmethod
    def start_lactation(cls, cow: Cow, calving_date: date) -> LactationCycle:
        """She calved: in milk, with a new lactation cycle."""
        cow.status = CowStatus.LACTATING
        cow.last_calving_date = calving_date
        previous = LactationCycleRepository.counted(cow.id).all()
        for cycle in previous:
            cycle.is_active = False
        cycle = LactationCycle(cow_id=cow.id, cycle_number=len(previous) + 1,
                               actual_calving_date=calving_date, is_active=True)
        db.session.add(cycle)
        return cycle

    @classmethod
    def state_before_calving(cls, cow: Cow) -> dict:
        """What ``start_lactation`` is about to change, as a CalvingRecord keeps it."""
        active = LactationCycleRepository.active(cow.id)
        return {'register_status': cow.status, 'milking_status': cls.compute(cow), 'dry_date': cls.dry_date(cow),
                'last_calving_date': cow.last_calving_date, 'active_cycle_id': active.id if active else None}

    @classmethod
    def restore_before_calving(cls, cow: Cow, cycle: Optional[LactationCycle], saved: CalvingRecord) -> None:
        """Undoes ``start_lactation``: her saved state again."""
        remaining = cls._stop_counting(cow, cycle)
        # An older calving entered after this one still stands.
        since = [other.actual_calving_date for other in remaining
                 if cycle is not None and other.id > cycle.id and other.actual_calving_date]
        cow.last_calving_date = max([*filter(None, [saved.last_calving_date]), *since], default=None)
        reopened = next((other for other in remaining if other.id == saved.active_cycle_id), None)
        if reopened is not None and not any(other.is_active for other in remaining):
            reopened.is_active = True
        if not cls._has_left(cow):
            cow.status = saved.register_status
            if saved.dry_date is not None:
                LactationCycleRepository.latest(cow.id).drying_date = saved.dry_date

    @classmethod
    def set_before_calving(cls, cow: Cow, cycle: Optional[LactationCycle], calved_on: date, milking_status,
                           dry_date=None) -> None:
        """Undoes ``start_lactation`` when her state was never saved: the status someone remembers, and
        the last calving still on record."""
        remaining = cls._stop_counting(cow, cycle)
        if cow.last_calving_date == calved_on:
            cow.last_calving_date = max(filter(None, (other.actual_calving_date for other in remaining)), default=None)
        latest = LactationCycleRepository.latest(cow.id)
        if latest is not None and not any(other.is_active for other in remaining):
            latest.is_active = True
        left_as = cow.status if cls._has_left(cow) else None
        cls._save_as_stated(cow, milking_status, dry_date)
        cow.status = left_as or cow.status

    @staticmethod
    def unmark_calved(cow: Cow, marked_on: date) -> None:
        """Takes back the date ``mark_calved`` gave her that day. Her milking status stays: what it was
        before was not kept."""
        if cow.last_calving_date == marked_on and not LactationCycleRepository.counted(cow.id).filter_by(
                actual_calving_date=marked_on).first():
            cow.last_calving_date = None

    @staticmethod
    def mark_calved(cow: Cow) -> None:
        """Her insemination was marked Calved, without a calving record (so no cycle to open)."""
        cow.status = CowStatus.LACTATING
        if not cow.last_calving_date:
            cow.last_calving_date = farm_today()

    # -- Internals -------------------------------------------------------------------------

    @classmethod
    def _has_left(cls, cow: Cow) -> bool:
        """Sold or dead since: that stays, whatever her milking status was."""
        return cow.status in cls.LEFT_HERD

    @staticmethod
    def _stop_counting(cow: Cow, cycle: Optional[LactationCycle]) -> list[LactationCycle]:
        """The cycle of an undone calving stays saved but counts nowhere. Returns her other cycles."""
        if cycle is not None:
            cycle.is_undone, cycle.is_active = True, False
            db.session.flush()
        return LactationCycleRepository.counted(cow.id).all()

    @staticmethod
    def _state_calving(cow: Cow, has_calved, last_calving_raw) -> None:
        """Whether a cow being added has calved, and when, as far as the farmer knows."""
        def refuse(field: str, message: str, reason: str):
            raise ApiError(ErrorCode.VALIDATION_ERROR, message, 400, fields={field: reason})

        if has_calved is not None and not isinstance(has_calved, bool):
            refuse('has_calved', 'has_calved must be true or false. Leave it out when unknown.', 'invalid')
        cow.has_calved = has_calved
        if last_calving_raw in (None, ''):
            return
        if not has_calved:
            refuse('last_calving_date', 'last_calving_date can only be given with has_calved true.',
                   'has_calved_required')
        try:
            day = date.fromisoformat(str(last_calving_raw))
        except ValueError:
            refuse('last_calving_date', 'last_calving_date must be in YYYY-MM-DD format.', 'invalid')
        if day > farm_today():
            refuse('last_calving_date', 'last_calving_date cannot be in the future.', 'in_future')
        if day < cow.date_of_birth:
            refuse('last_calving_date', 'last_calving_date cannot be before her date of birth.', 'before_birth')
        cow.last_calving_date = day

    @classmethod
    def _check_choice(cls, cow: Cow, raw, dry_date_raw) -> tuple[str, Optional[date]]:
        status = cls.parse(raw)
        dried_on = cls._parse_dry_date(cow, status, dry_date_raw)
        cls._refuse_contradiction(cow, status)
        return status, dried_on

    @classmethod
    def _save_as_stated(cls, cow: Cow, raw, dry_date_raw) -> None:
        """What someone says she is, not a change made today: Dry on a day nobody gave stays undated."""
        cls._save(cow, *cls._check_choice(cow, raw, dry_date_raw))

    @staticmethod
    def _has_dried(cycle: LactationCycle) -> bool:
        return cycle.drying_date is not None and cycle.drying_date <= farm_today()

    @staticmethod
    def _status_for_age(date_of_birth: Optional[date]) -> str:
        if not date_of_birth:
            return CowStatus.HEIFER
        age = relativedelta(farm_today(), date_of_birth)
        months = age.years * 12 + age.months
        return CowStatus.CALF if months < CALF_AGE_THRESHOLD_MONTHS else CowStatus.HEIFER

    @classmethod
    def _parse_dry_date(cls, cow: Cow, status: str, raw) -> Optional[date]:
        if raw in (None, ''):
            return None

        def refuse(message: str, reason: str):
            raise ApiError(ErrorCode.VALIDATION_ERROR, message, 400, fields={'dry_date': reason})

        if status != CowStatus.DRY:
            refuse('dry_date can only be given for a cow whose milking_status is Dry.', 'not_dry')
        try:
            day = date.fromisoformat(str(raw))
        except ValueError:
            refuse('dry_date must be in YYYY-MM-DD format.', 'invalid')
        if day > farm_today():
            refuse('dry_date cannot be in the future.', 'in_future')
        calved = cls.last_calving_date(cow)
        if calved is not None and day < calved:
            refuse(f'dry_date cannot be before her last calving ({calved.isoformat()}).', 'before_calving')
        return day

    @classmethod
    def _refuse_contradiction(cls, cow: Cow, status: str) -> None:
        """Calf and Heifer come from age and calving, so a choice they contradict could not stand."""
        if status not in (CowStatus.CALF, CowStatus.HEIFER):
            return
        cls._refuse_young_if_calved(cow, status)
        if status != cls._status_for_age(cow.date_of_birth):
            raise ApiError(
                ErrorCode.VALIDATION_ERROR,
                f'An animal is a Calf until {CALF_AGE_THRESHOLD_MONTHS} months and a Heifer after that. '
                'Check the milking status or the date of birth.',
                400, fields={'milking_status': 'age_mismatch'})

    @classmethod
    def _refuse_young_if_calved(cls, cow: Cow, status: str) -> None:
        if status in (CowStatus.CALF, CowStatus.HEIFER) and (cow.has_calved or cls.last_calving_date(cow) is not None):
            raise ApiError(ErrorCode.VALIDATION_ERROR, f'She has calved, so she cannot be a {status}.', 400,
                           fields={'milking_status': 'has_calved'})

    @staticmethod
    def _forget_dry_date(cycle: LactationCycle) -> None:
        if cycle.actual_calving_date is None:
            db.session.delete(cycle)  # It only held the dry date.
        else:
            cycle.drying_date = None

    @classmethod
    def _save(cls, cow: Cow, status: str, dried_on: Optional[date]) -> None:
        cow.status = status
        if status != CowStatus.LACTATING:
            cow.planned_dry_date = None  # Dried, or not in milk: nothing left to remind about.
        cycle = LactationCycleRepository.latest(cow.id)
        if status == CowStatus.DRY:
            if dried_on is None:
                return
            if cycle is None:
                # She was in milk before the app knew her: a cycle with no known calving holds the date.
                cycle = LactationCycle(cow_id=cow.id, cycle_number=1, is_active=True)
                db.session.add(cycle)
            cycle.drying_date = dried_on
        elif cycle is not None and (cycle.actual_calving_date is None or cls._has_dried(cycle)):
            cls._forget_dry_date(cycle)
