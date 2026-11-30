from __future__ import annotations

from app.models.finance import Customer
from app import db
from app.utils.context import tenant_scope
from sqlalchemy.exc import SQLAlchemyError



class CustomerRepository:
    @staticmethod
    def get_by_phone(phone_number: str, tenant_id: int | None = None) -> Customer:
        """Fetches a customer using the standard 2547XXXXXXXX format."""
        resolved_tenant_id = tenant_scope(tenant_id)
        query = Customer.query.filter_by(phone_number=phone_number)
        query = query.filter_by(tenant_id=resolved_tenant_id)
        return query.first()

    @staticmethod
    def credit_account(customer_id: int, amount: float, tenant_id: int | None = None) -> Customer:
        """Reduces the customer's outstanding balance."""
        try:
            resolved_tenant_id = tenant_scope(tenant_id)
            customer = Customer.query.filter_by(id=customer_id, tenant_id=resolved_tenant_id).first()
            if customer:
                # Assuming account_balance tracks what they owe. 
                # A payment reduces this balance.
                customer.account_balance -= amount
                db.session.commit()
            return customer
        except SQLAlchemyError as e:
            db.session.rollback()
            raise Exception("Database error while crediting customer account.")