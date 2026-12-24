"""What the demo herd looks like, in days before the seed day. Data only: it saves nothing.

Statuses are not listed here. They follow from what happened to each cow, once DemoHerdDiary has
recorded it through the app's own services.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

from app.models.livestock import BreedStatus
from app.services.drying_rules import DEFAULT_DAYS_TO_DRY
from app.services.reproduction_service import ReproductionService

PREGNANT, FAILED = 'Pregnant', 'Failed'

# The first days' milk is colostrum: the calf drinks it and nothing is recorded.
COLOSTRUM_DAYS = 4


@dataclass(frozen=True)
class CowPlan:
    tag: str
    name: str
    breed: str
    age_days: int
    calvings: Tuple[int, ...] = ()        # days ago, first to last
    peak_litres: float = 0.0              # daily yield at the peak of lactation
    dried: Optional[int] = None           # since her last calving
    dried_reason: str = 'planned'
    served: Optional[int] = None          # her latest insemination
    result: Optional[str] = None          # of its check; None: the check is pending
    checked: Optional[int] = None
    heat: Optional[int] = None            # a heat seen, not served
    dam_tag: Optional[str] = None         # born on the farm, at that cow's calving of the same day

    @property
    def has_calved(self) -> bool:
        return bool(self.calvings)

    @property
    def in_milk(self) -> bool:
        return self.has_calved and self.dried is None

    @property
    def checked_days_ago(self) -> int:
        return self.checked if self.checked is not None else self.served - ReproductionService.PREGNANCY_CHECK_DAYS

    def lactations(self) -> List[Tuple[int, Optional[int]]]:
        """(calved, dried) in days ago; ``dried`` is None while she is milked."""
        dried = [calved + DEFAULT_DAYS_TO_DRY for calved in self.calvings[1:]] + [self.dried]
        return list(zip(self.calvings, dried))

    def days_in_milk(self, days_ago: int) -> Optional[int]:
        """Days since calving on a day her milk was recorded; None when it was not."""
        for calved, dried in self.lactations():
            if calved - days_ago >= COLOSTRUM_DAYS and (dried is None or days_ago > dried):
                return calved - days_ago
        return None


HERD: List[CowPlan] = [
    # Her last calving cannot be undone: the calf, Tamu, has feeding and health records.
    CowPlan('SF-001', 'Malkia', BreedStatus.PEDIGREE, 2350, (1400, 1010, 545, 80), 7.6, served=14),
    # Her pregnancy check is due: the result can be recorded now.
    CowPlan('SF-002', 'Neema', BreedStatus.APPENDIX, 1900, (1000, 610, 118), 7.0, served=47),
    CowPlan('SF-003', 'Baraka', BreedStatus.INTERMEDIATE, 1650, (425, 35), 6.4, heat=1, dam_tag='SF-004'),
    CowPlan('SF-004', 'Zawadi', BreedStatus.PEDIGREE, 2700, (1650, 1285, 920, 555, 190), 6.8, served=105,
            result=PREGNANT, checked=40),
    CowPlan('SF-005', 'Faraja', BreedStatus.APPENDIX, 1500, (478, 88), 5.9, served=40, result=FAILED, checked=2,
            heat=2, dam_tag='SF-010'),
    CowPlan('SF-006', 'Imani', BreedStatus.INTERMEDIATE, 2100, (950, 560, 150), 6.2, served=70, result=PREGNANT),
    # Overdue to dry: 60 days before her calving was 6 days ago, and she is still milked.
    CowPlan('SF-007', 'Rehema', BreedStatus.FOUNDATION, 1800, (1000, 690, 310), 6.5, served=226, result=PREGNANT),
    CowPlan('SF-008', 'Tumaini', BreedStatus.APPENDIX, 1010, (20,), 6.0, dam_tag='SF-001'),
    # To be dried in 5 days.
    CowPlan('SF-009', 'Upendo', BreedStatus.INTERMEDIATE, 2500, (1420, 1050, 675, 300), 6.0, served=215,
            result=PREGNANT),
    CowPlan('SF-010', 'Amani', BreedStatus.PEDIGREE, 2900, (1890, 1500, 1110, 720, 330), 7.0, dried=40, served=265,
            result=PREGNANT),
    CowPlan('SF-011', 'Furaha', BreedStatus.APPENDIX, 2000, (1125, 735, 345), 6.5, dried=55, dried_reason='natural',
            served=250, result=PREGNANT),
    # In calf for the first time: a heifer, so never on the milking list.
    CowPlan('SF-012', 'Nuru', BreedStatus.INTERMEDIATE, 610, served=130, result=PREGNANT, dam_tag='SF-002'),
    CowPlan('SF-013', 'Pendo', BreedStatus.APPENDIX, 560, heat=0, dam_tag='SF-006'),
    CowPlan('SF-014', 'Tamu', BreedStatus.PEDIGREE, 80, dam_tag='SF-001'),
    CowPlan('SF-015', 'Shiru', BreedStatus.INTERMEDIATE, 150, dam_tag='SF-006'),
    # Calved yesterday: nothing is recorded since, so the calving can still be undone. (SF-016 was sold.)
    CowPlan('SF-017', 'Subira', BreedStatus.INTERMEDIATE, 1750, (785, 395, 1), 5.2),
    CowPlan('SF-018', 'Zuri', BreedStatus.INTERMEDIATE, 1, dam_tag='SF-017'),
]


def calf_born(dam: CowPlan, calved: int) -> Optional[CowPlan]:
    """The calf of that calving that stayed in the herd."""
    return next((plan for plan in HERD if plan.dam_tag == dam.tag and plan.age_days == calved), None)
