"""Answers to "has she dried by herself?" from someone who saw her being milked."""
from app import db
from app.utils.clock import utc_now


class StillMilkingAnswer(db.Model):
    """One answer: who said she is still milked, and when. Hides the question for a while
    (app/services/drying_question_service.py) and is kept as history."""
    __tablename__ = 'still_milking_answers'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False)
    cow_id = db.Column(db.Integer, db.ForeignKey('cows.id', ondelete='CASCADE'), nullable=False, index=True)
    answered_by = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    answered_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)

    __table_args__ = (db.Index('ix_still_milking_answers_tenant_answered', 'tenant_id', 'answered_at'),)
