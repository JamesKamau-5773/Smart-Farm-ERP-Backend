from __future__ import annotations

from datetime import datetime, timezone

from flask import current_app

from app import db
from app.models.livestock import AnimalTimelineEvent
from app.utils.clock import farm_timestamp_for, utc_now


class AnimalTimelineService:
    """Fans clinical/breeding writes out into the animal passport timeline.

    Medical and breeding records live in their own tables (medical_records,
    vet_visits, breeding_logs). The Animal Passport page only reads from
    animal_events, so every write path that creates a clinical or breeding
    record must also mirror a row here or the passport silently goes stale.
    """

    @staticmethod
    def event_timestamp(value=None) -> datetime:
        """When an event happened, as stored. A calendar day is that farm day at the farm's
        current wall-clock time (clock.farm_timestamp_for); a date-time without a zone is read
        as UTC; none means now."""
        if value is None:
            return utc_now()
        if not isinstance(value, datetime):
            return farm_timestamp_for(value)
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)

    @staticmethod
    def record_event(
        *,
        tenant_id: int,
        cow_id: int,
        event_type: str,
        title: str,
        description: str | None = None,
        event_date=None,
        event_data: dict | None = None,
        created_by=None,
    ) -> AnimalTimelineEvent | None:
        if tenant_id is None or cow_id is None:
            return None

        if isinstance(created_by, str):
            try:
                created_by = int(created_by)
            except (TypeError, ValueError):
                created_by = None

        resolved_date = AnimalTimelineService.event_timestamp(event_date)

        try:
            event = AnimalTimelineEvent(
                tenant_id=tenant_id,
                cow_id=cow_id,
                event_type=event_type,
                title=title,
                description=description,
                event_date=resolved_date,
                event_data=event_data or {},
                created_by=created_by,
            )
            db.session.add(event)
            db.session.commit()
            return event
        except Exception:
            # The timeline mirror is best-effort: never let it break the
            # primary medical/breeding write that already succeeded.
            db.session.rollback()
            current_app.logger.exception(
                "Failed to mirror event_type=%s for cow_id=%s into animal_events", event_type, cow_id
            )
            return None

    @staticmethod
    def update_breeding_event(
        *,
        tenant_id: int,
        breeding_log_id: int,
        cow_id: int,
        title: str,
        description: str,
        event_date,
        event_data: dict,
    ) -> AnimalTimelineEvent | None:
        try:
            event = next((candidate for candidate in AnimalTimelineEvent.query.filter_by(
                tenant_id=tenant_id,
                event_type='breeding',
            ).all() if (candidate.event_data or {}).get('breeding_log_id') == breeding_log_id), None)
            if event is None:
                return AnimalTimelineService.record_event(
                    tenant_id=tenant_id,
                    cow_id=cow_id,
                    event_type='breeding',
                    title=title,
                    description=description,
                    event_date=event_date,
                    event_data=event_data,
                )

            event.cow_id = cow_id
            event.title = title
            event.description = description
            event.event_date = AnimalTimelineService.event_timestamp(event_date)
            event.event_data = event_data
            db.session.commit()
            return event
        except Exception:
            db.session.rollback()
            current_app.logger.exception("Failed to update breeding timeline event for log_id=%s", breeding_log_id)
            return None
