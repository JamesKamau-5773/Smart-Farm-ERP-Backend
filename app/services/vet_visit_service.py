from datetime import date
from decimal import Decimal

from flask import jsonify

from app.repositories.cow_repo import CowRepository
from app.repositories.vet_visit_repo import VetVisitRepository
from app.services import follow_up_rules, health_case_rules, medicine
from app.services.animal_timeline_service import AnimalTimelineService
from app.utils.clock import utc_now
from app.utils.api_errors import ApiError, ErrorCode, error_response
from app.utils.text import optional_text


FOLLOW_UP_FIELDS = {'follow_up_status', 'follow_up_date', 'follow_up_required'}
# Null when not given or left empty. reason_for_visit is what the app calls signs of sickness,
# recommendations the follow-up instructions.
OPTIONAL_TEXT_FIELDS = ('reason_for_visit', 'diagnosis', 'recommendations', 'remarks', 'observations')


class VetVisitService:
    VALID_SEVERITIES = {'Low', 'Medium', 'High'}
    MAX_VET_NAME = 120

    @staticmethod
    def _parse_severity(value):
        """The severity somebody chose, or None: never one nobody chose."""
        severity = str(value or '').strip().title()
        if severity and severity not in VetVisitService.VALID_SEVERITIES:
            raise ApiError(ErrorCode.VALIDATION_ERROR, 'severity must be Low, Medium, or High.', 400,
                           fields={'severity': 'invalid'})
        return severity or None

    @staticmethod
    def _parse_follow_up_status(value):
        """The status that was sent, or None when none was."""
        status = str(value or '').strip()
        if status and status not in follow_up_rules.VALID_STATUSES:
            raise ApiError(ErrorCode.VALIDATION_ERROR, 'Invalid follow_up_status value.', 400,
                           fields={'follow_up_status': 'invalid'})
        return status or None

    @staticmethod
    def _parse_follow_up_date(value):
        if value in (None, ''):
            return None
        try:
            return date.fromisoformat(str(value))
        except ValueError:
            raise ApiError(ErrorCode.VALIDATION_ERROR, 'follow_up_date must be in YYYY-MM-DD format.', 400,
                           fields={'follow_up_date': 'invalid'})

    @staticmethod
    def _require(**given):
        """The fields a new record must have. An edit may leave them out or empty: it then keeps the saved ones."""
        missing = {field: 'required' for field, value in given.items() if not value}
        if missing:
            raise ApiError(ErrorCode.VALIDATION_ERROR, f"Required: {', '.join(missing)}.", 400, fields=missing)

    @staticmethod
    def _set_status(visit, status):
        """The completion date belongs to Completed: set on completing, kept while it stays so, cleared on reopening."""
        if status != 'Completed':
            visit.follow_up_completed_at = None
        elif visit.follow_up_status != 'Completed' or visit.follow_up_completed_at is None:
            visit.follow_up_completed_at = utc_now()
        visit.follow_up_status = status

    @staticmethod
    def _parse_vet_name(value):
        """The vet's name as given, or None: nobody's name is ever filled in for them."""
        if value is not None and not isinstance(value, str):
            why = 'invalid'
        else:
            name = (value or '').strip() or None
            if name is None or len(name) <= VetVisitService.MAX_VET_NAME:
                return name
            why = 'too_long'
        raise ApiError(ErrorCode.VALIDATION_ERROR,
                       f'vet_name must be text of at most {VetVisitService.MAX_VET_NAME} characters.', 400,
                       fields={'vet_name': why})

    @staticmethod
    def _serialize_visit(visit):
        return {
            'id': visit.id,
            'animal_id': visit.animal_id,
            'cow_id': visit.animal_id,
            'vet_id': visit.vet_id,
            'vet_name': visit.vet_name,
            'visit_date': visit.visit_date.isoformat(),
            'reason_for_visit': visit.reason_for_visit,
            'diagnosis': visit.diagnosis,
            'medications': medicine.as_list(visit.medications),
            'recommendations': visit.recommendations,
            'remarks': visit.remarks,
            'observations': visit.observations,
            'severity': visit.severity,
            'follow_up_required': visit.follow_up_required,
            'follow_up_date': visit.follow_up_date.isoformat() if visit.follow_up_date else None,
            'follow_up_status': visit.follow_up_status,
            'follow_up_completed_at': visit.follow_up_completed_at.isoformat() if visit.follow_up_completed_at else None,
            'created_at': visit.created_at.isoformat() if visit.created_at else None,
        }

    @staticmethod
    def log_visit(tenant_id: int, vet_id: int, data: dict):
        animal_id = data.get('animal_id') or data.get('cow_id')
        visit_date_raw = data.get('visit_date')
        chosen_status = VetVisitService._parse_follow_up_status(data.get('follow_up_status'))
        VetVisitService._require(cow_id=animal_id, visit_date=visit_date_raw, follow_up_status=chosen_status)

        try:
            animal_id = int(animal_id)
            visit_date = date.fromisoformat(str(visit_date_raw))
        except (TypeError, ValueError):
            return error_response(ErrorCode.VALIDATION_ERROR, 'Invalid animal_id or visit_date format (YYYY-MM-DD).', status=400)

        livestock = CowRepository.get_by_id(animal_id, tenant_id=tenant_id)
        if not livestock:
            return error_response(ErrorCode.NOT_FOUND, 'Livestock not found in registry.', status=404)

        severity = VetVisitService._parse_severity(data.get('severity'))

        follow_up_date = VetVisitService._parse_follow_up_date(data.get('follow_up_date'))
        if chosen_status == 'Scheduled' and follow_up_date is None:
            return error_response(ErrorCode.VALIDATION_ERROR, 'follow_up_date is required when follow-up is due.', status=400)

        medications = medicine.parse(data.get('medications'))
        vet_name = VetVisitService._parse_vet_name(data.get('vet_name'))

        visit = VetVisitRepository.create(
            tenant_id=tenant_id,
            animal_id=animal_id,
            vet_id=vet_id,
            vet_name=vet_name,
            visit_date=visit_date,
            **{field: optional_text(data.get(field)) for field in OPTIONAL_TEXT_FIELDS},
            medications=medications,
            severity=severity,
            follow_up_required=follow_up_rules.is_waiting(
                chosen_status, follow_up_date, asked_for=bool(data.get('follow_up_required'))),
            follow_up_date=follow_up_date,
            follow_up_status=chosen_status,
            follow_up_completed_at=utc_now() if chosen_status == 'Completed' else None,
        )

        # Mirror onto the animal passport timeline so it shows up there too.
        AnimalTimelineService.record_event(
            tenant_id=tenant_id,
            cow_id=animal_id,
            event_type='medical',
            title=visit.reason_for_visit or 'Health record',
            description=visit.diagnosis or visit.remarks,
            event_date=visit.visit_date,
            event_data={
                'vet_visit_id': visit.id,
                'medications': medicine.as_list(visit.medications),
                'follow_up_required': visit.follow_up_required,
                'follow_up_date': visit.follow_up_date.isoformat() if visit.follow_up_date else None,
            },
            created_by=vet_id,
        )

        return jsonify({'message': 'Vet visit recorded successfully.', 'visit': VetVisitService._serialize_visit(visit)}), 201

    @staticmethod
    def list_visits(tenant_id: int):
        visits = VetVisitRepository.list_by_tenant(tenant_id)
        return jsonify([VetVisitService._serialize_visit(visit) for visit in visits]), 200

    @staticmethod
    def schedule_follow_up(tenant_id: int, visit_id: int, data: dict):
        visit = VetVisitRepository.get_by_id_for_tenant(visit_id, tenant_id)
        if not visit:
            return error_response(ErrorCode.NOT_FOUND, 'Vet visit not found for this tenant.', status=404)

        follow_up_date = VetVisitService._parse_follow_up_date(data.get('follow_up_date'))
        if follow_up_date is None:
            return error_response(ErrorCode.VALIDATION_ERROR, 'follow_up_date is required.', status=400)

        visit.follow_up_required = True
        visit.follow_up_date = follow_up_date
        VetVisitService._set_status(visit, 'Scheduled')
        VetVisitRepository.save()

        return jsonify({'message': 'Follow-up scheduled.', 'visit': VetVisitService._serialize_visit(visit)}), 200

    @staticmethod
    def complete_follow_up(tenant_id: int, visit_id: int, data: dict):
        visit = VetVisitRepository.get_by_id_for_tenant(visit_id, tenant_id)
        if not visit:
            return error_response(ErrorCode.NOT_FOUND, 'Vet visit not found for this tenant.', status=404)

        visit.follow_up_required = bool(data.get('follow_up_required', False))
        VetVisitService._set_status(visit, 'Completed')
        VetVisitRepository.save()

        return jsonify({'message': 'Follow-up marked as completed.', 'visit': VetVisitService._serialize_visit(visit)}), 200

    @staticmethod
    def list_pending_follow_ups(tenant_id: int):
        visits = VetVisitRepository.list_pending_follow_ups(tenant_id)
        return jsonify([VetVisitService._serialize_visit(visit) for visit in visits]), 200

    @staticmethod
    def summary(tenant_id: int) -> dict:
        return VetVisitRepository.count_each(tenant_id, health_case_rules.figures())

    @staticmethod
    def update_visit(tenant_id: int, visit_id: int, data: dict):
        visit = VetVisitRepository.get_by_id_for_tenant(visit_id, tenant_id)
        if not visit:
            return error_response(ErrorCode.NOT_FOUND, 'Vet visit not found for this tenant.', status=404)

        chosen_status = VetVisitService._parse_follow_up_status(data.get('follow_up_status'))
        if 'vet_name' in data:
            visit.vet_name = VetVisitService._parse_vet_name(data['vet_name'])

        if 'severity' in data:
            visit.severity = VetVisitService._parse_severity(data['severity'])

        if chosen_status == 'Scheduled' and not data.get('follow_up_date', visit.follow_up_date):
            return error_response(ErrorCode.VALIDATION_ERROR, 'follow_up_date is required when follow-up is due.', status=400)

        animal_id = data.get('animal_id') or data.get('cow_id')
        if animal_id not in (None, ''):
            try:
                animal_id = int(animal_id)
            except (TypeError, ValueError):
                return error_response(ErrorCode.VALIDATION_ERROR, 'Invalid animal_id format.', status=400)

            livestock = CowRepository.get_by_id(animal_id, tenant_id=tenant_id)
            if not livestock:
                return error_response(ErrorCode.NOT_FOUND, 'Livestock not found in registry.', status=404)
            visit.animal_id = animal_id

        visit_date_raw = data.get('visit_date')
        if visit_date_raw not in (None, ''):
            try:
                visit.visit_date = date.fromisoformat(str(visit_date_raw))
            except (TypeError, ValueError):
                return error_response(ErrorCode.VALIDATION_ERROR, 'visit_date must be in YYYY-MM-DD format.', status=400)

        for field in OPTIONAL_TEXT_FIELDS:
            if field in data:
                setattr(visit, field, optional_text(data[field]))

        if 'medications' in data:
            visit.medications = medicine.parse(data.get('medications'))

        if FOLLOW_UP_FIELDS & data.keys():
            VetVisitService._edit_follow_up(visit, data, chosen_status)

        VetVisitRepository.save()
        return jsonify({'message': 'Vet visit updated successfully.', 'visit': VetVisitService._serialize_visit(visit)}), 200

    @staticmethod
    def _edit_follow_up(visit, data: dict, chosen_status):
        """The follow-up as edited. No status sent, or null, keeps the saved one: the app sends null when the
        status was not touched, and that must not reopen a closed record."""
        day = visit.follow_up_date
        if 'follow_up_date' in data:
            day = VetVisitService._parse_follow_up_date(data['follow_up_date'])
        asked_for = data.get('follow_up_required')
        status = chosen_status or visit.follow_up_status
        if chosen_status is None and asked_for is False and day is None and status in follow_up_rules.OPEN_STATUSES:
            status = None  # The follow-up was taken away, so its saved status no longer holds.
        if asked_for is None:
            removed = visit.follow_up_date is not None and day is None
            asked_for = visit.follow_up_required and not removed

        visit.follow_up_date = day
        VetVisitService._set_status(visit, status)
        visit.follow_up_required = follow_up_rules.is_waiting(status, day, asked_for=bool(asked_for))
