"""What one delivery would cost and leave owing, before it is saved. Priced by DeliveryService, as the save is;
saves and locks nothing."""
from __future__ import annotations

from app.services.customer_archive_service import CustomerArchive
from app.services.customer_service import CustomerService
from app.services.request_values import parse_day_or_refuse, parse_id_or_refuse, parse_liters_or_refuse
from app.services.delivery_service import DeliveryPrice, DeliveryService
from app.utils.api_errors import ApiError, ErrorCode


class DeliveryPreview:
    @staticmethod
    def of(tenant_id: int, query) -> dict:
        """``query``: the fields of ``POST /api/finance/deliveries``, by the same names."""
        customer_id = parse_id_or_refuse(query.get('customer_id'), 'customer_id')
        day = parse_day_or_refuse(query.get('date'), 'date', future_allowed=True)
        liters = parse_liters_or_refuse(query.get('liters_delivered'), 'liters_delivered')
        personal = parse_liters_or_refuse(query.get('personal_consumption_liters') or 0, 'personal_consumption_liters',
                                          at_most=liters)
        customer = CustomerService.get_for_tenant(tenant_id, customer_id)
        CustomerArchive.refuse_new_delivery(customer)  # as the save refuses it
        price = DeliveryPrice.of(customer, liters, personal)
        problem = DeliveryService.problem_with(customer, price)
        if problem:
            raise ApiError(ErrorCode.VALIDATION_ERROR, 'This delivery cannot be priced: check its litres.', 400,
                           fields={'liters_delivered': problem})
        return {
            'customer_id': customer.id,
            'date': day.isoformat(),
            'liters_delivered': float(price.liters),
            'personal_consumption_liters': float(price.personal_liters),
            'billable_liters': float(price.billable_liters),
            'price_per_liter': float(price.rate),
            'amount': float(price.total),
            'current_balance': float(customer.account_balance or 0),
            'new_balance': float(DeliveryService.balance_after(customer, price)),
        }
