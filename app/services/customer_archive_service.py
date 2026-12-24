"""Archiving a buyer of the Buyers page (a customer): hidden from lists and new deliveries, nothing deleted.

Every delivery, payment, adjustment and the balance stay on record, and payments and corrections are still taken, so a
buyer who owes can settle after being archived. Archiving one with a balance needs ``confirm_balance_kept: true``. A
restored buyer is listed and takes deliveries again. Who may: ``customers.archive`` (app/services/access_policy.py).
Each change of status is recorded in the audit trail (app/services/customer_archive_record.py); a repeat records nothing.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import true

from app.models.finance import Customer
from app.services import archive_filter, customer_archive_record
from app.services.delivery_confirmation import is_confirmed
from app.utils.api_errors import ApiError, ErrorCode

CONFIRM_BALANCE_KEPT = 'confirm_balance_kept'
ARCHIVED_REASON = 'inactive'  # the reason a delivery to an archived buyer is refused (``fields.customer_id``)


class CustomerArchive:
    @staticmethod
    def is_archived(customer: Customer) -> bool:
        return customer.status != Customer.ACTIVE

    @staticmethod
    def list_filter(raw_status):
        """The SQL condition of the list's ``status`` filter (active by default)."""
        key = archive_filter.list_status(raw_status)
        if key == archive_filter.ALL:
            return true()
        return Customer.status == Customer.ACTIVE if key == archive_filter.ACTIVE else Customer.status != Customer.ACTIVE

    @classmethod
    def set_archived(cls, customer: Customer, archived: bool, data: dict) -> Customer:
        """Archive or restore. The caller commits."""
        return cls.archive(customer, data) if archived else cls.restore(customer)

    @classmethod
    def archive(cls, customer: Customer, data: dict) -> Customer:
        balance = Decimal(customer.account_balance or 0)
        if not cls.is_archived(customer) and balance != 0 and not is_confirmed(data or {}, CONFIRM_BALANCE_KEPT):
            raise ApiError(ErrorCode.CUSTOMER_ARCHIVE_CONFIRM_BALANCE,
                           f'{customer.name} still has a balance of KES {balance:,.2f}. Archiving keeps it on record: '
                           f'send {CONFIRM_BALANCE_KEPT}: true to archive.', 409,
                           details={'balance': float(balance)})
        cls._change_status(customer, Customer.INACTIVE)
        return customer

    @classmethod
    def restore(cls, customer: Customer) -> Customer:
        cls._change_status(customer, Customer.ACTIVE)
        return customer

    @classmethod
    def _change_status(cls, customer: Customer, status: str) -> None:
        before = customer.status
        if before == status:
            return
        customer.status = status
        customer_archive_record.stage(customer, archived=cls.is_archived(customer), before=before)

    @classmethod
    def refuse_new_delivery(cls, customer: Customer) -> None:
        """400 VALIDATION_ERROR, ``fields.customer_id = inactive``, as the bulk route says it per row."""
        if cls.is_archived(customer):
            raise ApiError(ErrorCode.VALIDATION_ERROR,
                           f'Nothing was saved: {customer.name} is archived. Restore the buyer to record deliveries.',
                           400, fields={'customer_id': ARCHIVED_REASON})
