from datetime import timedelta, date

from app.utils.clock import farm_today


class ReproductionService:
    # Standard Biological Constants
    GESTATION_DAYS = 280
    DRYING_OFFSET = 60
    STEAMING_OFFSET = 21

    # Reproduction timing after an insemination (AI): the one place these rules live.
    RETURN_TO_HEAT_CHECK_DAYS = 21  # watch for the cow returning to heat (she is not pregnant if she does)
    PREGNANCY_CHECK_DAYS = 45       # pregnancy diagnosis due
    OUTCOME_PENDING = 'Pending'     # a breeding log whose outcome is not recorded yet

    @classmethod
    def calculate_milestones(cls, insemination_date: date) -> dict:
        """
        Calculates biological milestones based on the date of AI service.
        """
        expected_calving = insemination_date + timedelta(days=cls.GESTATION_DAYS)
        drying_date = expected_calving - timedelta(days=cls.DRYING_OFFSET)
        steaming_date = expected_calving - timedelta(days=cls.STEAMING_OFFSET)

        return {
            "expected_calving_date": expected_calving,
            "drying_date": drying_date,
            "steaming_date": steaming_date,
            "return_to_heat_check_date": insemination_date + timedelta(days=cls.RETURN_TO_HEAT_CHECK_DAYS),
            "pregnancy_check_date": insemination_date + timedelta(days=cls.PREGNANCY_CHECK_DAYS),
        }

    @classmethod
    def insemination_timing(cls, insemination_date: date | None, status: str | None, today: date | None = None) -> dict:
        """Days since AI and which check is due, for one breeding log.

        A check is due only while the outcome is not recorded (status Pending). From day 21 the
        farmer watches for a return to heat; from day 45 the pregnancy check is due instead (the
        two are never due together). ``days_post_ai`` is None only when there is no AI date.
        """
        if insemination_date is None:
            return {'days_post_ai': None, 'return_to_heat_check_date': None,
                    'return_to_heat_check_due': False, 'pregnancy_check_due': False}
        days = ((today or farm_today()) - insemination_date).days
        pending = status == cls.OUTCOME_PENDING
        return {
            'days_post_ai': days,
            'return_to_heat_check_date': (insemination_date + timedelta(days=cls.RETURN_TO_HEAT_CHECK_DAYS)).isoformat(),
            'return_to_heat_check_due': pending and cls.RETURN_TO_HEAT_CHECK_DAYS <= days < cls.PREGNANCY_CHECK_DAYS,
            'pregnancy_check_due': pending and days >= cls.PREGNANCY_CHECK_DAYS,
        }

    @staticmethod
    def get_next_heat_window(last_heat_date: date) -> tuple:
        """
        Predicts the next 21-day heat window.
        Observation starts on day 18 and ends on day 24.
        """
        observation_start = last_heat_date + timedelta(days=18)
        observation_end = last_heat_date + timedelta(days=24)
        return (observation_start, observation_end)
