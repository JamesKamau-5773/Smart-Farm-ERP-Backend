from app import db
from app.utils.clock import utc_now


class Farm(db.Model):
    __tablename__ = 'farms'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id'), nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime(timezone=True), default=utc_now)
    # Which of Morning, Midday, Evening the farm milks, in that order; NULL is the default
    # (MilkSession.FARM_DEFAULT). Read through ``sessions``; set by PATCH /api/farm/settings.
    milking_sessions = db.Column(db.JSON, nullable=True)
    # The phone printed on customer receipts (E.164), chosen by the owner; NULL prints none.
    # Set by PATCH /api/farm/settings; copied into each receipt's snapshot when it is issued.
    receipt_phone = db.Column(db.String(20), nullable=True)

    @property
    def sessions(self) -> list:
        from app.models.supply import MilkSession

        return MilkSession.ordered(self.milking_sessions or MilkSession.FARM_DEFAULT)
