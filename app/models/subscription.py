"""The subscription ledger: one immutable list of entries per farm (tenant).

The farm is billed, not its users, so every entry belongs to a tenant. Entries are never edited
or deleted (the ORM refuses here, a database trigger refuses in the migration); a correction is
a new entry (a REVOCATION names the entry it cancels). Statuses, period ends and the credit
balance are derived from these entries and the clock (app/services/subscription_status.py),
never stored.
"""
from sqlalchemy import event

from app import db
from app.utils.clock import utc_now


class LedgerKind:
    TRIAL_GRANT = 'TRIAL_GRANT'    # written when a workspace is created: its trial days (30, or 0)
    PAYMENT = 'PAYMENT'            # months bought, the amount charged and the amount quoted
    COMP = 'COMP'                  # free days (at most 90 each) with a reason
    REVOCATION = 'REVOCATION'      # cancels a COMP or a PAYMENT recorded by mistake
    REFUND_NOTE = 'REFUND_NOTE'    # money returned; lowers the credit balance, not the period

    ALL = (TRIAL_GRANT, PAYMENT, COMP, REVOCATION, REFUND_NOTE)
    REVOCABLE = (PAYMENT, COMP)


class SubscriptionLedgerEntry(db.Model):
    __tablename__ = 'subscription_ledger_entries'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id'), nullable=False, index=True)
    kind = db.Column(db.String(20), nullable=False)
    # TRIAL_GRANT and COMP: days granted. PAYMENT: months bought.
    days = db.Column(db.Integer, nullable=True)
    months = db.Column(db.Integer, nullable=True)
    # PAYMENT: the amount charged and the amount quoted for those months on that day (the
    # difference is credit). REFUND_NOTE: the amount returned. Whole KES.
    amount_kes = db.Column(db.Numeric(12, 2), nullable=True)
    quoted_amount_kes = db.Column(db.Numeric(12, 2), nullable=True)
    # PAYMENT: the tier, the active cows it was set from, and the price table (its effective date).
    tier = db.Column(db.String(10), nullable=True)
    active_cows = db.Column(db.Integer, nullable=True)
    price_table_date = db.Column(db.Date, nullable=True)
    reference = db.Column(db.String(64), nullable=True)   # e.g. the M-Pesa receipt code
    reason = db.Column(db.Text, nullable=True)
    revokes_entry_id = db.Column(
        db.Integer, db.ForeignKey('subscription_ledger_entries.id'), nullable=True, unique=True,
    )
    # TRIAL_GRANT: keyed hash of the owner's phone (never the phone), for "one trial per phone".
    trial_phone_hash = db.Column(db.String(64), nullable=True, index=True)
    # When the entry counts from (the payment or comp time); recorded_at is when it was written.
    effective_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)
    recorded_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)

    __table_args__ = (
        db.CheckConstraint(
            "kind IN ('TRIAL_GRANT', 'PAYMENT', 'COMP', 'REVOCATION', 'REFUND_NOTE')",
            name='ck_subscription_ledger_kind',
        ),
        db.CheckConstraint('days IS NULL OR days >= 0', name='ck_subscription_ledger_days'),
        db.CheckConstraint('months IS NULL OR months > 0', name='ck_subscription_ledger_months'),
        db.CheckConstraint('amount_kes IS NULL OR amount_kes >= 0', name='ck_subscription_ledger_amount'),
        # One trial per farm.
        db.Index('uq_subscription_ledger_one_trial', 'tenant_id', unique=True,
                 postgresql_where=db.text("kind = 'TRIAL_GRANT'")),
        db.Index('ix_subscription_ledger_tenant_effective', 'tenant_id', 'effective_at', 'id'),
        # A receipt credits one farm once.
        db.Index('uq_subscription_ledger_payment_reference', 'reference', unique=True,
                 postgresql_where=db.text("kind = 'PAYMENT'")),
    )


@event.listens_for(SubscriptionLedgerEntry, 'before_update')
@event.listens_for(SubscriptionLedgerEntry, 'before_delete')
def prevent_ledger_mutation(mapper, connection, target):
    raise ValueError('Subscription ledger entries are append-only; record a new entry instead.')


class PaymentStatus:
    PENDING = 'PENDING'                  # pushed to the phone; no definite answer yet
    PAID = 'PAID'                        # confirmed and recorded in the ledger
    FAILED = 'FAILED'                    # cancelled, timed out on the phone, refused by Daraja...
    EXPIRED = 'EXPIRED'                  # no definite answer within 24 hours
    AMOUNT_MISMATCH = 'AMOUNT_MISMATCH'  # paid, but not the amount asked: settled by hand

    ALL = (PENDING, PAID, FAILED, EXPIRED, AMOUNT_MISMATCH)


class SubscriptionPaymentRequest(db.Model):
    """One M-Pesa STK push for a farm's subscription, from start to a definite answer.

    What is charged (amount, tier, active animals, price table) is frozen when it starts. The phone
    is kept only masked and as a keyed hash. At most one PENDING request per farm.
    """
    __tablename__ = 'subscription_payment_requests'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id'), nullable=False, index=True)
    # Who started it: the audit actor of the ledger entry it becomes.
    requested_by_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    plan = db.Column(db.String(10), nullable=False)
    months = db.Column(db.Integer, nullable=False)
    amount_kes = db.Column(db.Numeric(12, 2), nullable=False)
    tier = db.Column(db.String(10), nullable=False)
    active_cows = db.Column(db.Integer, nullable=False)
    price_table_date = db.Column(db.Date, nullable=False)
    phone_masked = db.Column(db.String(20), nullable=False)
    phone_hash = db.Column(db.String(64), nullable=False)
    account_reference = db.Column(db.String(12), nullable=False)
    status = db.Column(db.String(20), nullable=False, default=PaymentStatus.PENDING)
    # Daraja's ids; the checkout id is set once Daraja accepts the push.
    merchant_request_id = db.Column(db.String(64), nullable=True)
    checkout_request_id = db.Column(db.String(64), nullable=True, unique=True)
    result_code = db.Column(db.String(20), nullable=True)
    mpesa_receipt = db.Column(db.String(32), nullable=True, unique=True)
    # What M-Pesa reported paid, and when (the transaction time, UTC; the start when settled by query).
    paid_amount_kes = db.Column(db.Numeric(12, 2), nullable=True)
    paid_at = db.Column(db.DateTime(timezone=True), nullable=True)
    ledger_entry_id = db.Column(db.Integer, db.ForeignKey('subscription_ledger_entries.id'), nullable=True, unique=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)
    last_queried_at = db.Column(db.DateTime(timezone=True), nullable=True)
    completed_at = db.Column(db.DateTime(timezone=True), nullable=True)

    __table_args__ = (
        db.CheckConstraint(
            "status IN ('PENDING', 'PAID', 'FAILED', 'EXPIRED', 'AMOUNT_MISMATCH')",
            name='ck_subscription_payment_requests_status',
        ),
        db.CheckConstraint("plan IN ('MONTHLY', 'YEARLY')", name='ck_subscription_payment_requests_plan'),
        db.CheckConstraint('months > 0 AND amount_kes > 0', name='ck_subscription_payment_requests_amount'),
        # One payment in flight per farm.
        db.Index('uq_subscription_payment_requests_one_pending', 'tenant_id', unique=True,
                 postgresql_where=db.text("status = 'PENDING'")),
        db.Index('ix_subscription_payment_requests_status_created', 'status', 'created_at'),
    )


class UnmatchedMpesaPayment(db.Model):
    """A success callback (valid token) that matches no payment request: money arrived that no
    stored push explains (e.g. the push timed out on the server but the payer paid). It never
    credits time; it is listed for settlement by hand. One row per receipt; the phone only masked."""
    __tablename__ = 'subscription_unmatched_mpesa_payments'

    id = db.Column(db.Integer, primary_key=True)
    mpesa_receipt = db.Column(db.String(32), nullable=False, unique=True)
    checkout_request_id = db.Column(db.String(64), nullable=True)
    amount_kes = db.Column(db.Numeric(12, 2), nullable=True)
    phone_masked = db.Column(db.String(20), nullable=True)
    transaction_at = db.Column(db.DateTime(timezone=True), nullable=True)   # UTC
    received_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)


class ClaimStatus:
    PENDING = 'PENDING'      # the farm says it paid; the platform admin has not checked yet
    APPROVED = 'APPROVED'    # checked and recorded in the ledger as a PAYMENT
    REJECTED = 'REJECTED'    # checked and refused, with the reason the farm sees

    ALL = (PENDING, APPROVED, REJECTED)


class SubscriptionPaymentClaim(db.Model):
    """A farm's word that it paid its subscription by M-Pesa outside the app (Send Money, Buy
    Goods or paybill), with the M-Pesa confirmation code. It never credits time by itself: the
    platform admin checks the code and approves it, which writes the ledger PAYMENT through
    ``subscription_payments.record_payment``, or rejects it with a reason.

    What was owed (tier, active animals, price table, amount quoted) is frozen when the claim is
    made, like an STK request. At most one PENDING claim per farm; a code is never claimed twice
    unless the earlier claim was rejected.
    """
    __tablename__ = 'subscription_payment_claims'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id'), nullable=False, index=True)
    submitted_by_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    plan = db.Column(db.String(10), nullable=False)
    months = db.Column(db.Integer, nullable=False)
    amount_kes = db.Column(db.Numeric(12, 2), nullable=False)           # what the farm says it sent
    quoted_amount_kes = db.Column(db.Numeric(12, 2), nullable=False)    # what was owed for those months
    tier = db.Column(db.String(10), nullable=False)
    active_cows = db.Column(db.Integer, nullable=False)
    price_table_date = db.Column(db.Date, nullable=False)
    mpesa_code = db.Column(db.String(32), nullable=False)
    paid_on = db.Column(db.Date, nullable=False)                         # farm day the money was sent
    status = db.Column(db.String(10), nullable=False, default=ClaimStatus.PENDING)
    decided_by_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    decided_at = db.Column(db.DateTime(timezone=True), nullable=True)
    reject_reason = db.Column(db.Text, nullable=True)
    ledger_entry_id = db.Column(db.Integer, db.ForeignKey('subscription_ledger_entries.id'), nullable=True, unique=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utc_now)

    __table_args__ = (
        db.CheckConstraint("status IN ('PENDING', 'APPROVED', 'REJECTED')", name='ck_subscription_payment_claims_status'),
        db.CheckConstraint("plan IN ('MONTHLY', 'YEARLY')", name='ck_subscription_payment_claims_plan'),
        db.CheckConstraint('months > 0 AND amount_kes > 0', name='ck_subscription_payment_claims_amount'),
        # One claim waiting per farm.
        db.Index('uq_subscription_payment_claims_one_pending', 'tenant_id', unique=True,
                 postgresql_where=db.text("status = 'PENDING'")),
        # A code is claimed once (a rejected claim frees it, e.g. after a typo).
        db.Index('uq_subscription_payment_claims_code', 'mpesa_code', unique=True,
                 postgresql_where=db.text("status <> 'REJECTED'")),
        db.Index('ix_subscription_payment_claims_status_created', 'status', 'created_at'),
    )
