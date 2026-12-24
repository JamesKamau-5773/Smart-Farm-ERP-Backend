from app.models.supply import MilkLog, MilkSession
from app.repositories.supply_repo import MilkRepository
from app.repositories.cow_repo import CowRepository
from flask import jsonify
from app import db
from app.utils.clock import farm_timestamp_for, farm_today, to_farm_date, utc_now
from app.services.drying_question_service import DryingQuestionService
from app.services.milk_duplicate_guard import MilkDuplicateGuard
from app.services.milking_status_service import MilkingStatusService
from app.utils.api_errors import ApiError, ErrorCode, error_response

class ProductionService:
    # Set the anomaly threshold (e.g., a drop > 15% triggers a warning)
    ANOMALY_THRESHOLD_PERCENT = 0.15
    # The drop rule compares a record with the cow's average for the same milking session over
    # this many days before it. Milk lists send the same baseline as ``vs_avg_litres`` (BR-025).
    ANOMALY_WINDOW_DAYS = 7

    @staticmethod
    def evaluate_drop(cow_id: int, amount: float, session: str, tenant_id: int, reference_dt):
        """``(is_drop, average, warning)`` for a record of ``amount`` litres at ``reference_dt``.

        The one milk-drop rule: more than ANOMALY_THRESHOLD_PERCENT below the cow's average for
        the same session over the ANOMALY_WINDOW_DAYS before the record. No average (no earlier
        record of that session in the window) means no verdict, so not a drop.
        """
        average = MilkRepository.get_cow_average_yield(
            cow_id, days=ProductionService.ANOMALY_WINDOW_DAYS, tenant_id=tenant_id,
            as_of=reference_dt, session=session,
        )
        if average <= 0:
            return False, None, None
        if float(amount) >= average * (1 - ProductionService.ANOMALY_THRESHOLD_PERCENT):
            return False, average, None
        percent = round(ProductionService.ANOMALY_THRESHOLD_PERCENT * 100)
        warning = (
            f"Warning: Yield of {float(amount):g}L is >{percent}% below her {average:.1f}L "
            f"{str(session).lower()} average. Health check recommended."
        )
        return True, average, warning

    @staticmethod
    def refuse_if_future(day) -> None:
        """Nobody has milked tomorrow's milk yet, by the farm's calendar (Africa/Nairobi)."""
        if day > farm_today():
            raise ApiError(ErrorCode.VALIDATION_ERROR, 'milking_date cannot be in the future.', 400,
                           fields={'milking_date': 'in_future'})

    @staticmethod
    def refuse_if_dry(cow, day) -> None:
        """No milk for a day she was dry. Judged by the milking date, so an entry from before she
        dried off is accepted however late it arrives."""
        if not MilkingStatusService.was_dry_on(cow, day):
            return
        dry_date = MilkingStatusService.dry_date(cow)
        raise ApiError(
            ErrorCode.COW_DRY_ON_DATE,
            f"{cow.name or cow.tag_number} was dry on {day.isoformat()} and should not be milked.",
            details={'cow_id': cow.id, 'milking_date': day.isoformat(),
                     'dry_date': dry_date.isoformat() if dry_date else None},
        )

    @staticmethod
    def recheck_drop(log: MilkLog, previous_date, user_id: int | None = None) -> None:
        """Re-apply the drop rule after a record's litres, session or date changed.

        Keeps the flag, the list status and the milk-drop alerts in step with the corrected record:
        a new drop raises an alert; a record that is no longer a drop closes its day's alert if no one
        has started on it and no other record that day is still a drop. Verified records keep their
        status. Does not commit.
        """
        was_drop = bool(log.anomaly_flag)
        is_drop, average, warning = ProductionService.evaluate_drop(
            log.cow_id, float(log.amount_liters), log.session, log.tenant_id, log.timestamp,
        )
        log.anomaly_flag = is_drop
        verified = str(log.status or '').upper() == MilkLog.STATUS_VERIFIED or log.verified_at is not None
        if not verified:
            log.status = MilkLog.STATUS_FLAGGED if is_drop else \
                         MilkLog.STATUS_ISOLATED if not log.is_saleable else \
                         MilkLog.STATUS_RECORDED

        new_date = to_farm_date(log.timestamp)
        moved = previous_date is not None and previous_date != new_date
        db.session.flush()

        if was_drop and previous_date is not None and (not is_drop or moved):
            if not MilkRepository.has_other_flagged_log(log, previous_date):
                for alert in MilkRepository.unreviewed_drop_alerts(log.cow_id, log.tenant_id, previous_date):
                    alert.status = 'RESOLVED'
                    alert.investigation_notes = (
                        'Closed automatically: the milk record was corrected and is no longer a drop.'
                    )
                    alert.investigated_by = int(user_id) if user_id else None
                    alert.investigated_at = utc_now()

        if is_drop and (not was_drop or moved):
            if not MilkRepository.has_drop_alert(log.cow_id, log.tenant_id, new_date) and \
                    not DryingQuestionService.is_suspected_dry(CowRepository.get_by_id(log.cow_id, log.tenant_id)):
                MilkRepository.create_drop_alert(
                    cow_id=log.cow_id, tenant_id=log.tenant_id, alert_date=new_date,
                    missing_milk_liters=average - float(log.amount_liters), reason=warning, commit=False,
                )

    @staticmethod
    def correct_yield(log_id: int, tenant_id: int, changes: dict, user_id: int | None = None) -> MilkLog:
        """Applies an edit: any of ``amount``, ``session``, ``milking_date`` and ``milker_employee_id``,
        already validated. Everything is checked before anything changes, so a refusal changes nothing."""
        log = MilkRepository.get_log(log_id, tenant_id)
        cow = CowRepository.lock(log.cow_id, tenant_id) if log else None
        log = MilkRepository.get_log(log_id, tenant_id)  # Again, now that nobody else can move it.
        if not log or not cow:
            raise ApiError(ErrorCode.NOT_FOUND, 'Production record not found.', 404)

        previous = (float(log.amount_liters), log.session, to_farm_date(log.timestamp))
        amount = changes.get('amount', previous[0])
        session = changes.get('session', previous[1])
        day = changes.get('milking_date', previous[2])
        if 'milking_date' in changes:
            ProductionService.refuse_if_future(day)
        if day != previous[2]:
            ProductionService.refuse_if_dry(cow, day)
        # A record that stays where it is may be corrected, even one of an old duplicate pair.
        if (session, day) != previous[1:]:
            MilkDuplicateGuard.check(cow, session, day, moving=log)

        log.amount_liters, log.session = amount, session
        if day != previous[2]:
            log.timestamp = farm_timestamp_for(day, log.timestamp)
        if 'milker_employee_id' in changes:
            log.milker_employee_id = changes['milker_employee_id']
        # A corrected record is judged again by the drop rule, so its flag, status and the day's
        # milk-drop alert agree with what it now says.
        if (amount, session, day) != previous:
            ProductionService.recheck_drop(log, previous_date=previous[2], user_id=user_id)
        db.session.commit()
        return log

    @staticmethod
    def log_daily_yield(cow_id: int, amount: float, session: str, user_id: int, tenant_id: int, milking_date,
                        source: str = MilkLog.SOURCE_APP, milker_employee_id: int | None = None):
        """Processes the milking entry, applies intelligence, and securely logs it.
        ``milking_date`` is always the caller's: there is no fallback to the day it arrived."""
        livestock_id = cow_id

        # Sessions are stored and returned as Morning / Midday / Evening only.
        canonical_session = MilkSession.normalize(session)
        if canonical_session is None:
            return error_response(ErrorCode.VALIDATION_ERROR, "session must be Morning, Midday or Evening.", status=400, extra={'fields': {"session": "invalid"}})
        session = canonical_session
        
        # 1. Validate Livestock and retrieve current Hardlock state
        livestock = CowRepository.get_by_id(livestock_id, tenant_id=tenant_id)
        if not livestock:
            return error_response(ErrorCode.NOT_FOUND, "Cow not found.", status=404)
        
        if not livestock.is_active:
            return error_response(ErrorCode.VALIDATION_ERROR, f"Livestock {livestock.tag_number} is no longer active and should not be milked.", status=400)

        # 1b. Retries of the same submission are replayed by the idempotency middleware before
        # reaching here, so the guard only stops a genuine second entry.
        try:
            ProductionService.refuse_if_future(milking_date)
            ProductionService.refuse_if_dry(livestock, milking_date)
            MilkDuplicateGuard.check(livestock, session, milking_date)
        except ApiError as refusal:
            return refusal.to_response()  # Callers of this function (WhatsApp included) read its answer.

        # 2. Safety First: Inherit the Farmer's Hardlock decision
        # If the livestock is locked for medical reasons, this specific milk log is flagged as NOT saleable.
        is_saleable = not livestock.is_hardlocked

        # 3. Anomaly Detection (same session, 7-day average), anchored to the submitted milking date
        # so backdated entries are compared against the average leading up to that date, not today.
        reference_dt = farm_timestamp_for(milking_date)
        is_anomaly, historical_average, warning_msg = ProductionService.evaluate_drop(
            livestock_id, amount, session, tenant_id, reference_dt,
        )

        # 4. Commit the Log
        log = MilkRepository.create_log(
            cow_id=livestock_id,
            amount=amount,
            session=session,
            recorded_by=user_id,
            tenant_id=tenant_id,
            is_saleable=is_saleable,
            is_anomaly=is_anomaly,
            milking_date=milking_date,
            source=source,
            milker_employee_id=milker_employee_id,
        )

        # 4b. Raise a manager-review alert so the drop actually surfaces in the review queue. Not while the
        # farm is already asked whether she has dried by herself: that is the same thing.
        if is_anomaly and not DryingQuestionService.is_suspected_dry(livestock):
            MilkRepository.create_drop_alert(
                cow_id=livestock_id,
                tenant_id=tenant_id,
                alert_date=to_farm_date(log.timestamp),
                missing_milk_liters=historical_average - amount,
                reason=warning_msg
            )

        # 5. Prepare the Smart Response
        response = {
            "message": "Milk logged successfully.",
            "id": log.id,
            "log_id": log.id,
            "cow_id": log.cow_id,
            "cow_name": livestock.name,
            "amount": float(log.amount_liters),
            "session": log.session,
            "milkingDate": to_farm_date(log.timestamp).isoformat() if log.timestamp else None,
            "status": log.status,
            "saleable": is_saleable,
            "anomaly_detected": is_anomaly,
            "recorded_by": log.recorded_by,
            "recorded_via": log.source,
            "milker_id": log.milker_employee_id,
        }
        
        # Add actionable warnings to the response payload if necessary
        if not is_saleable:
            response["alert_safety"] = "MILK IS ISOLATED. Livestock is under medical isolation. Do not mix with commercial batch."
        if warning_msg:
            response["alert_health"] = warning_msg

        return jsonify(response), 201