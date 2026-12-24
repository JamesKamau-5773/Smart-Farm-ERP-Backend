from app.repositories.medical_repo import MedicalRepository
from app.repositories.cow_repo import CowRepository
from app.services.animal_timeline_service import AnimalTimelineService
from app.services import medicine
from app.services.audit_service import record_audit
from app.services.milk_hold_service import MilkHoldService
from app.services.milk_withdrawal_service import MilkWithdrawalService
from flask import jsonify
from app.utils.api_errors import ErrorCode, error_response

class MedicalService:
    @staticmethod
    def log_clinical_visit(tenant_id, cow_id, vet_id, data):
        """Processes Vet input and suggests a hardlock if withdrawal days > 0."""
        livestock_id = cow_id

        # 1. Validate Livestock Exists
        livestock = CowRepository.get_by_id(livestock_id, tenant_id=tenant_id)
        if not livestock:
            return error_response(ErrorCode.NOT_FOUND, "Cow not found in registry.", status=404)

        # 2. Extract Data
        diagnosis = data.get('diagnosis')
        medication = data.get('medication')
        withdrawal_days = int(data.get('withdrawal_days', 0))
        remarks = data.get('remarks')

        if not diagnosis:
            return error_response(ErrorCode.VALIDATION_ERROR, "Diagnosis is required for clinical logs.", status=400)

        # 3. Save Record
        record = MedicalRepository.create_record(tenant_id, livestock_id, vet_id, diagnosis, medication, withdrawal_days, remarks)

        # 3b. Mirror onto the animal passport timeline so it shows up there too.
        AnimalTimelineService.record_event(
            tenant_id=tenant_id,
            cow_id=livestock_id,
            event_type='medical',
            title=diagnosis,
            description=remarks,
            event_date=record.visit_date,
            event_data={
                'medical_record_id': record.id,
                'medications': medicine.as_list(medication),
                'withdrawal_days_recommended': withdrawal_days,
            },
            created_by=vet_id,
        )

        # 4. Generate Alert Payload
        response = {
            "message": "Clinical record saved successfully.",
            "record": {
                "id": record.id,
                "cow_id": record.cow_id,
                "vet_id": record.vet_id,
                "visit_date": record.visit_date.isoformat() if record.visit_date else None,
                "diagnosis": record.diagnosis,
                "medications": medicine.as_list(record.medication),
                "withdrawal_days_recommended": record.withdrawal_days_recommended,
                "remarks": record.remarks,
                "created_at": record.visit_date.isoformat() if record.visit_date else None,
                "created_by": vet_id,
            },
            "record_id": record.id,
            "requires_hardlock": withdrawal_days > 0,
            "alert": f"Suggested withdrawal period of {withdrawal_days} days. Farmer action required." if withdrawal_days > 0 else "No withdrawal period necessary."
        }
        
        return jsonify(response), 201

    @staticmethod
    def enforce_hardlock(tenant_id, cow_id, is_locked, user_id, ip_address, override_reason=None):
        """Processes the Farmer's decision to lock/unlock livestock."""
        livestock_id = cow_id
        livestock = CowRepository.get_by_id(livestock_id, tenant_id=tenant_id)
        if not livestock:
            return error_response(ErrorCode.NOT_FOUND, "Cow not found in registry.", status=404)

        if not is_locked:
            MilkWithdrawalService.check_release(livestock, tenant_id, override_reason)
            MilkHoldService.clear(livestock)
            if (override_reason or '').strip():
                record_audit(
                    user_id=user_id, action='RELEASE_MILK_DURING_WITHDRAWAL', entity_type='Livestock',
                    entity_id=livestock.id, old_value={'is_hardlocked': True},
                    new_value={'is_hardlocked': False, 'override_reason': override_reason.strip()}, ip_address=ip_address,
                )

        updated_livestock = MedicalRepository.toggle_hardlock(tenant_id, livestock_id, is_locked, user_id, ip_address)
        
        status = "LOCKED (Internal Use Only)" if is_locked else "UNLOCKED (Saleable)"
        return jsonify({
            "message": f"Livestock {updated_livestock.tag_number} is now {status}.",
            "cow_id": updated_livestock.id,
            "cow_name": updated_livestock.name,
            "tag_number": updated_livestock.tag_number,
            "is_hardlocked": updated_livestock.is_hardlocked,
            "updated_by": user_id,
            "updated_at": None,
        }), 200