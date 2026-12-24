"""Writes the demo herd's life, oldest day first, with the services the app uses when a farmer records it.

So every status, lactation, outcome and timeline event is what the app itself would have saved. Run it
inside ``one_transaction``: the services commit their own work.
"""
from __future__ import annotations

import random
from datetime import date, datetime, time, timedelta
from typing import Callable, Dict, Iterator, List, Tuple

from app import db
from app.models.livestock import BreedStatus, Cow, SemenInventory
from app.repositories.breeding_repo import BreedingLogRepository
from app.services.animal_status_update import apply_new_animal_fields
from app.services.breeding_service import BreedingService
from app.services.calving_choices import LIVE_BIRTH
from app.services.calving_service import CalvingService
from app.services.demo_account import DemoAccount
from app.services.demo_herd_plan import FAILED, HERD, PREGNANT, CowPlan, calf_born
from app.services.dry_off_service import DryOffService
from app.services.reproduction_service import ReproductionService
from app.utils.clock import farm_timezone

SERVICE_FEE_KES = 1500

# (days ago, what to record)
Entry = Tuple[int, Callable[[], None]]


class DemoHerdDiary:
    def __init__(self, *, tenant_id: int, today: date, herdsman_id: int, vet_id: int,
                 straws: List[SemenInventory], rng: random.Random):
        self.tenant_id, self.today, self.rng = tenant_id, today, rng
        self.herdsman_id, self.vet_id = herdsman_id, vet_id
        self.straw_ids = [straw.id for straw in straws]
        self.cow_ids: Dict[str, int] = {}

    def write(self) -> Dict[str, Cow]:
        """Records everything and returns the herd by tag."""
        for plan in HERD:
            if plan.dam_tag is None:
                self._bought(plan)
        # The sort keeps entries of one day in the order each cow's life lists them.
        for _days_ago, record in sorted((entry for plan in HERD for entry in self._life(plan)), key=lambda e: -e[0]):
            record()
        found = {cow.id: cow for cow in Cow.query.filter_by(tenant_id=self.tenant_id)}
        return {tag: found[cow_id] for tag, cow_id in self.cow_ids.items()}

    def _life(self, plan: CowPlan) -> Iterator[Entry]:
        for number, (calved, dried) in enumerate(plan.lactations()):
            if calf_born(plan, calved):
                served = calved + ReproductionService.GESTATION_DAYS
                checked = served - ReproductionService.PREGNANCY_CHECK_DAYS
                yield served, lambda days=served: self._serve(plan, days)
                yield checked, lambda days=checked: self._check(plan, days, PREGNANT)
            yield calved, lambda days=calved: self._calve(plan, days)
            if dried is not None:
                reason = plan.dried_reason if number == len(plan.calvings) - 1 else 'planned'
                yield dried, lambda days=dried, why=reason: self._dry(plan, days, why)
        if plan.served is not None:
            yield plan.served, lambda: self._serve(plan, plan.served, seen_in_heat=True)
            if plan.result is not None:
                yield plan.checked_days_ago, lambda: self._check(plan, plan.checked_days_ago, plan.result)
        if plan.heat is not None:
            yield plan.heat, lambda: self._heat(plan, plan.heat, time(6, 15), 'HIGH',
                                                ['standing heat', 'swollen vulva'], 'Serve within 12 hours.')

    # -- what a farmer records ---------------------------------------------------------------

    def _bought(self, plan: CowPlan) -> None:
        cow = Cow(tenant_id=self.tenant_id, tag_number=plan.tag, name=plan.name, breed_status=plan.breed,
                  date_of_birth=self._day(plan.age_days), is_active=True,
                  sire_name=db.session.get(SemenInventory, self.rng.choice(self.straw_ids)).bull_name,
                  birth_weight_kg=self._birth_weight())
        apply_new_animal_fields(cow, {})
        db.session.add(cow)
        db.session.commit()
        self.cow_ids[plan.tag] = cow.id

    def _calve(self, plan: CowPlan, days_ago: int) -> None:
        data = {'calving_date': self._at(days_ago, time(15, 40)), 'delivery_outcome': LIVE_BIRTH, 'calving_ease': 'Normal'}
        calf = calf_born(plan, days_ago)
        if calf is not None:
            data.update(calf_tag=calf.tag, calf_name=calf.name, calf_sex='Female', breed_status=calf.breed,
                        birth_weight=self._birth_weight())
        answer, status = CalvingService.record_calving(
            tenant_id=self.tenant_id, cow_id_or_tag=self.cow_ids[plan.tag], data=data, user_id=self.herdsman_id)
        if status != 201:
            raise RuntimeError(f'The calving of {plan.tag}, {days_ago} days ago, was refused: {answer}')
        if calf is not None:
            self.cow_ids[calf.tag] = answer['calf']['id']

    def _dry(self, plan: CowPlan, days_ago: int, reason: str) -> None:
        DryOffService.confirm(self.tenant_id, self.cow_ids[plan.tag],
                              {'reason': reason, 'dry_date': self._day(days_ago).isoformat()}, self.herdsman_id)

    def _serve(self, plan: CowPlan, days_ago: int, *, seen_in_heat: bool = False) -> None:
        data = {'cow_id': self.cow_ids[plan.tag], 'provided_by': 'FARM', 'semen_id': self._straw_for(plan),
                'insemination_date': self._day(days_ago).isoformat(), 'insemination_time': '09:30',
                'technician_name': 'County AI Service', 'service_fee': SERVICE_FEE_KES,
                'farm_location': DemoAccount.FARM_LOCATION}
        if seen_in_heat:
            data['heat_observation_id'] = self._heat(plan, days_ago + 1, time(17, 15), 'HIGH',
                                                     ['standing to be mounted', 'clear mucus', 'restless'])
        BreedingService.record_insemination(self.tenant_id, data)

    def _check(self, plan: CowPlan, days_ago: int, result: str) -> None:
        check = {'status': result, 'check_date': self._day(days_ago).isoformat()}
        if result != FAILED:
            check['confirmation_method'] = 'palpation'
        BreedingService.update_insemination_outcome(
            self.tenant_id, self._latest_insemination(plan), check,
            user_id=self.herdsman_id if result == FAILED else self.vet_id)

    def _heat(self, plan: CowPlan, days_ago: int, seen_at: time, intensity: str, signs: List[str],
              notes: str = '') -> int:
        return BreedingService.record_heat_observation(self.tenant_id, self.herdsman_id, {
            'cow_id': self.cow_ids[plan.tag], 'observed_at': self._at(days_ago, seen_at), 'intensity': intensity,
            'signs': signs, 'notes': notes})['id']

    # -- helpers -----------------------------------------------------------------------------

    def _day(self, days_ago: int) -> date:
        return self.today - timedelta(days=days_ago)

    def _at(self, days_ago: int, at: time) -> str:
        return datetime.combine(self._day(days_ago), at, tzinfo=farm_timezone()).isoformat()

    def _birth_weight(self) -> float:
        return round(self.rng.uniform(32, 42), 1)

    def _straw_for(self, plan: CowPlan) -> int:
        """Foundation cows are put to the second bull."""
        return self.straw_ids[1 if plan.breed == BreedStatus.FOUNDATION else 0]

    def _latest_insemination(self, plan: CowPlan) -> int:
        return BreedingLogRepository.get_most_recent_for_cow(self.cow_ids[plan.tag], self.tenant_id).id
