from __future__ import annotations

from datetime import date, datetime, timezone

from flask import current_app

from app import db
from app.models.livestock import AnimalTimelineEvent
from app.utils.clock import farm_timestamp_for, to_farm_date, utc_now
from app.utils.text import shorten

MAX_TITLE = AnimalTimelineEvent.__table__.c.title.type.length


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
    def insemination_description(expected_calving_date) -> str:
        """What an insemination event says. Never its outcome, which changes after the event is
        saved: the API reads that live (animal_timeline_view)."""
        return f'Expected calving: {expected_calving_date.isoformat()}'

    @staticmethod
    def add_event(*, tenant_id: int, cow_id: int, event_type: str, title: str, description: str | None = None,
                  event_date=None, event_data: dict | None = None, created_by: int | None = None) -> AnimalTimelineEvent:
        """An event saved together with the change it records. The caller commits; ``record_event`` is for
        events written after a commit, which may be lost without undoing it. A title too long for the timeline is
        shortened, so the event is never lost for it; the record it comes from keeps the full text."""
        event = AnimalTimelineEvent(
            tenant_id=tenant_id, cow_id=cow_id, event_type=event_type, title=shorten(title, MAX_TITLE), description=description,
            event_date=AnimalTimelineService.event_timestamp(event_date), event_data=event_data or {},
            created_by=created_by)
        db.session.add(event)
        return event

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

        try:
            event = AnimalTimelineService.add_event(
                tenant_id=tenant_id, cow_id=cow_id, event_type=event_type, title=title, description=description,
                event_date=event_date, event_data=event_data, created_by=created_by)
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
    def update_outcome_event(*, tenant_id: int, cow_id: int, event_type: str, breeding_log_id: int | None,
                             status: str, event_date=None, event_data: dict) -> bool:
        """Adds to the latest event that announced this outcome of this insemination, keeping what it
        already says. Returns False when there is no such event."""
        event = AnimalTimelineService._outcome_event(tenant_id, cow_id, event_type, breeding_log_id, status)
        if event is None:
            return False
        event.event_data = {**event.event_data, **event_data}
        if event_date is not None:
            event.event_date = AnimalTimelineService.event_timestamp(event_date)
        db.session.commit()
        return True

    @staticmethod
    def day_outcome_was_recorded(*, tenant_id: int, cow_id: int, event_type: str, breeding_log_id: int,
                                 status: str) -> date | None:
        """The farm day someone recorded this outcome (not the day of the check); None when no event says."""
        event = AnimalTimelineService._outcome_event(tenant_id, cow_id, event_type, breeding_log_id, status)
        return to_farm_date(event.created_at) if event is not None else None

    @staticmethod
    def _outcome_event(tenant_id: int, cow_id: int, event_type: str, breeding_log_id: int | None,
                       status: str) -> AnimalTimelineEvent | None:
        """The latest event that announced this outcome of this insemination."""
        events = AnimalTimelineEvent.query.filter_by(
            tenant_id=tenant_id, cow_id=cow_id, event_type=event_type).order_by(AnimalTimelineEvent.id.desc())
        for event in events:
            saved = event.event_data if isinstance(event.event_data, dict) else {}
            if saved.get('status') == status and saved.get('breeding_log_id') == breeding_log_id:
                return event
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
