"""Customer (milk delivery account) changes: create, update and delete.

A customer is deleted only when nothing refers to it: no deliveries, payments or other
ledger rows, and no balance. History is never deleted; a customer with history can be
archived instead (app/services/customer_archive_service.py).
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import func, select

from app import db
from app.models.finance import Customer
from app.services.customer_archive_service import CustomerArchive
from app.services.customer_request import parse_details, refuse_balance
from app.utils.api_errors import ApiError

_UPDATABLE_FIELDS = ('name', 'phone_number', 'daily_contract_liters', 'agreed_rate_per_liter')


class CustomerService:
    @staticmethod
    def get_for_tenant(tenant_id: int, customer_id: int) -> Customer:
        customer = db.session.query(Customer).filter_by(id=customer_id, tenant_id=tenant_id).first()
        if customer is None:
            raise ApiError('NOT_FOUND', 'Customer not found.', 404)
        return customer

    @staticmethod
    def new(tenant_id: int, data: dict) -> Customer:
        """A new customer, who owes nothing yet. The caller has checked name and phone, and commits."""
        refuse_balance(data, 0)
        customer = Customer(
            tenant_id=tenant_id, name=data['name'], phone_number=data['phone_number'],
            daily_contract_liters=data.get('daily_contract_liters'), agreed_rate_per_liter=data.get('agreed_rate_per_liter'),
            account_balance=0, status=Customer.ACTIVE, **parse_details(data))
        db.session.add(customer)
        return customer

    @staticmethod
    def apply_update(customer: Customer, data: dict) -> Customer:
        """Applies frontend keys to the customer, or none of them when one is refused. The caller commits."""
        refuse_balance(data, customer.account_balance)
        if 'is_active' in data:  # archive or restore, by the one rule (balance confirmation)
            CustomerArchive.set_archived(customer, not bool(data['is_active']), data)
        for field, value in parse_details(data).items():
            setattr(customer, field, value)
        for field in _UPDATABLE_FIELDS:
            if field in data:
                setattr(customer, field, data[field])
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
