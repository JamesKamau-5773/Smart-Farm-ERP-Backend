"""What the calving event on the timeline cannot say: the state it changed, and whether it was undone."""
from app import db


class CalvingRecord(db.Model):
    """One per calving event. A calving saved before this table existed gets its row when it is
    undone, with ``state_saved`` False: the mother's earlier state was never kept."""
    __tablename__ = 'calving_records'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False, index=True)
    event_id = db.Column(db.Integer, db.ForeignKey('animal_events.id', ondelete='CASCADE'), nullable=False)
    lactation_cycle_id = db.Column(db.Integer, db.ForeignKey('lactation_cycles.id', ondelete='SET NULL'), nullable=True)

    # The mother just before the calving (MilkingState and BreedingState of the status services).
    state_saved = db.Column(db.Boolean, nullable=False)
    register_status = db.Column(db.String(50), nullable=True)
    milking_status = db.Column(db.String(50), nullable=True)
    dry_date = db.Column(db.Date, nullable=True)
    last_calving_date = db.Column(db.Date, nullable=True)
    active_cycle_id = db.Column(db.Integer, db.ForeignKey('lactation_cycles.id', ondelete='SET NULL'), nullable=True)
    pregnancy_status = db.Column(db.String(50), nullable=True)
    due_date = db.Column(db.Date, nullable=True)
    planned_dry_date = db.Column(db.Date, nullable=True)
    insemination_outcome = db.Column(db.String(20), nullable=True)

    # Once undone: the calves it archived, and who undid it, when and why.
    calf_ids = db.Column(db.JSON, nullable=True)
    undone_at = db.Column(db.DateTime(timezone=True), nullable=True)
    undone_by = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    undo_reason = db.Column(db.String(200), nullable=True)

    __table_args__ = (db.UniqueConstraint('event_id', name='uq_calving_records_event_id'),)
