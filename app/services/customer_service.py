"""Customer (milk delivery account) changes: update and delete.

A customer is deleted only when nothing refers to it: no deliveries, payments or other
ledger rows, and no balance. History is never deleted; a customer with history can be
archived instead (``is_active: false``).
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import func, select

from app import db
from app.models.finance import Customer
from app.utils.api_errors import ApiError

ACTIVE = 'Active'
INACTIVE = 'Inactive'
_UPDATABLE_FIELDS = ('name', 'phone_number', 'daily_contract_liters', 'agreed_rate_per_liter')


class CustomerService:
    @staticmethod
    def get_for_tenant(tenant_id: int, customer_id: int) -> Customer:
        customer = db.session.query(Customer).filter_by(id=customer_id, tenant_id=tenant_id).first()
        if customer is None:
            raise ApiError('NOT_FOUND', 'Customer not found.', 404)
        return customer

    @staticmethod
    def apply_update(customer: Customer, data: dict) -> Customer:
        """Applies frontend keys to the customer. The caller commits."""
        for field in _UPDATABLE_FIELDS:
            if field in data:
                setattr(customer, field, data[field])
        if 'is_active' in data:
            customer.status = ACTIVE if bool(data['is_active']) else INACTIVE
        return customer

    @staticmethod
    def history_counts(customer: Customer) -> dict:
        """Rows in every table that refers to this customer (found from the schema, so none is missed)."""
        counts = {}
        for table in db.metadata.sorted_tables:
            for column in table.columns:
                if any(fk.column.table.name == Customer.__tablename__ for fk in column.foreign_keys):
                    count = db.session.execute(
                        select(func.count()).select_from(table).where(column == customer.id)
                    ).scalar()
                    if count:
                        counts[table.name] = count
        return counts

    @staticmethod
    def delete(tenant_id: int, customer_id: int) -> dict:
        customer = CustomerService.get_for_tenant(tenant_id, customer_id)
        if CustomerService.history_counts(customer):
            raise ApiError(
                'CUSTOMER_HAS_HISTORY',
                f'Cannot delete customer {customer.name}: deliveries or payments are recorded. '
                'Archive the customer instead.',
                409,
                can_archive=True,
            )
        balance = Decimal(customer.account_balance or 0)
        if balance != 0:
            raise ApiError(
                'CUSTOMER_HAS_BALANCE',
                f'Cannot delete customer {customer.name}: the balance is KES {balance:,.2f}. '
                'Settle or write off the balance first.',
                409,
            )
        name = customer.name
        db.session.delete(customer)
        db.session.commit()
        return {'id': customer_id, 'deleted': True, 'message': f'Customer {name} deleted successfully.'}
