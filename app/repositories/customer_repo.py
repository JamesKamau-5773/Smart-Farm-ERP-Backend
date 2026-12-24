from __future__ import annotations

from app.models.finance import Customer
from app import db
from app.utils.context import tenant_scope
from sqlalchemy.exc import SQLAlchemyError



class CustomerRepository:
    @staticmethod
    def list_active(tenant_id: int) -> list[Customer]:
        return Customer.query.filter_by(tenant_id=tenant_id, status=Customer.ACTIVE).order_by(
            Customer.name, Customer.id).all()

    @staticmethod
    def list_all(tenant_id: int) -> list[Customer]:
        """Every customer of the tenant, archived ones included."""
        return Customer.query.filter_by(tenant_id=tenant_id).order_by(Customer.name, Customer.id).all()

    @staticmethod
    def get(customer_id: int, tenant_id: int) -> Customer | None:
        return Customer.query.filter_by(id=customer_id, tenant_id=tenant_id).first()

    @staticmethod
    def lock_many(customer_ids, tenant_id: int) -> dict[int, Customer]:
        """The farm's customers among these ids, held until the caller commits. Always locked in id order,
        so two requests for the same customers take turns instead of waiting for each other."""
        customers = Customer.query.filter(Customer.tenant_id == tenant_id, Customer.id.in_(customer_ids)).order_by(
            Customer.id).populate_existing().with_for_update().all()
        return {customer.id: customer for customer in customers}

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