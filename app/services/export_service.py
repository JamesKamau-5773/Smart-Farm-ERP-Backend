from __future__ import annotations

from datetime import datetime

from sqlalchemy import desc

from app import db
from app.models.livestock import BreedingLog, Cow, MedicalRecord, SemenInventory
from app.models.supply import MilkLog
from app.repositories.cow_repo import CowRepository
from app.services.cow_status_service import CowStatusService
from app.utils.clock import to_farm_time, utc_now


class AnimalPassportService:
    @staticmethod
    def _normalize_sort_value(value):
        if value is None:
            return datetime.min
        if isinstance(value, datetime):
            if value.tzinfo is not None:
                return to_farm_time(value).replace(tzinfo=None)
            return value
        return datetime.combine(value, datetime.min.time())

    @staticmethod
    def _format_datetime(value):
        if value is None:
            return None
        if isinstance(value, datetime):
            return to_farm_time(value).strftime('%d %b %Y, %H:%M')
        return value.strftime('%d %b %Y')

    @staticmethod
    def _build_event(*, date_value, category, title, details, sort_value):
        return {
            'date': AnimalPassportService._format_datetime(date_value),
            'category': category,
            'title': title,
            'details': details,
            'sort_value': AnimalPassportService._normalize_sort_value(sort_value),
        }

    @staticmethod
    def build_passport_context(*, animal_id: int, tenant_id: int):
        animal = CowRepository.get_by_id(animal_id, tenant_id=tenant_id)
        if animal is None:
            return None

        events = []

        milk_logs = (
            MilkLog.query.filter_by(cow_id=animal_id, tenant_id=tenant_id)
            .order_by(desc(MilkLog.timestamp))
            .all()
        )
        for log in milk_logs:
            events.append(
                AnimalPassportService._build_event(
                    date_value=log.timestamp,
                    category='Milk Yield',
                    title=f'{float(log.amount_liters):.2f} L in {log.session}',
                    details=(
                        f"Saleable: {'Yes' if log.is_saleable else 'No'} | "
                        f"Anomaly: {'Yes' if log.anomaly_flag else 'No'}"
                    ),
                    sort_value=log.timestamp,
                )
            )

        medical_records = (
            MedicalRecord.query.filter_by(cow_id=animal_id, tenant_id=tenant_id)
            .order_by(desc(MedicalRecord.visit_date))
            .all()
        )
        for record in medical_records:
            events.append(
                AnimalPassportService._build_event(
                    date_value=record.visit_date,
                    category='Medical',
                    title=record.diagnosis,
                    details=(
                        f"Medication: {record.medication or 'N/A'} | "
                        f"Withdrawal days: {record.withdrawal_days_recommended}"
                    ),
                    sort_value=record.visit_date,
                )
            )

        breeding_logs = (
            db.session.query(BreedingLog, SemenInventory)
            .outerjoin(SemenInventory, SemenInventory.id == BreedingLog.inventory_semen_id)
            .filter(BreedingLog.cow_id == animal_id, BreedingLog.tenant_id == tenant_id)
            .order_by(desc(BreedingLog.insemination_date))
            .all()
        )
        for breeding_log, semen in breeding_logs:
            sire_label = semen.bull_name if semen else (breeding_log.external_sire_code or 'Unknown sire')
            straw_label = semen.straw_code if semen else (breeding_log.external_sire_code or 'N/A')
            events.append(
                AnimalPassportService._build_event(
                    date_value=breeding_log.insemination_date,
                    category='Breeding',
                    title=f'Inseminated with {sire_label}',
                    details=(
                        f"Straw: {straw_label} | Status: {breeding_log.status} | "
                        f"Expected calving: {AnimalPassportService._format_datetime(breeding_log.expected_calving_date) or 'N/A'}"
                    ),
                    sort_value=datetime.combine(breeding_log.insemination_date, datetime.min.time()),
                )
            )

        events.sort(key=lambda item: item['sort_value'], reverse=True)
        for event in events:
            event.pop('sort_value', None)

        animal_context = {
            'id': animal.id,
            'tag_number': animal.tag_number,
            'name': animal.name or 'Unnamed Animal',
            'breed_status': animal.breed_status,
            'date_of_birth': animal.date_of_birth.strftime('%d %b %Y'),
            'current_status': animal.current_status,
            'is_active': animal.is_active,
            'is_hardlocked': animal.is_hardlocked,
            'birth_weight_kg': float(animal.birth_weight_kg) if animal.birth_weight_kg is not None else None,
            **CowStatusService.compute_status_fields(animal, tenant_id),
        }

        return {
            'animal': animal_context,
            'events': events,
            'generated_at': utc_now().strftime('%d %b %Y, %H:%M UTC'),
        }
