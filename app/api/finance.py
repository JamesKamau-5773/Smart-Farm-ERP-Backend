from __future__ import annotations

import io
import os

from flask import Blueprint, current_app, g, request, jsonify, make_response, send_file
from flask_jwt_extended import jwt_required, get_jwt_identity
from sqlalchemy import case, func, or_
from sqlalchemy.exc import IntegrityError
from decimal import Decimal, InvalidOperation
from datetime import datetime
from app import db
from app.models.finance import Buyer, CostClass, Customer, Delivery, ReceiptAuditLog, SalesLedger, Transaction, TransactionStatus, TransactionType, TransactionCategory
from app.models.user import Role
from app.services.payment_service import PaymentService
from app.services import ledger_category_policy
from app.services.ledger_correction_service import LedgerCorrectionService
from app.services.payment_correction_service import PaymentCorrectionService
from app.services.ledger_correction_policy import LedgerCorrectionPolicy
from app.services import balance_adjustment_view, customer_balances
from app.services.balance_adjustment_service import BalanceAdjustmentService
from app.services.buyer_service import BuyerService, DuplicateBuyerError
from app.services.customer_service import CustomerService
from app.services.delivery_confirmation import (
    CONFIRM_OVER_AVAILABLE, CONFIRM_REPEAT, ProposedDelivery, ask_first, is_confirmed,
)
from app.services.delivery_form import DeliveryForm
from app.services.delivery_preview import DeliveryPreview
from app.services.delivery_service import DeliveryPrice, DeliveryService
from app.services.animal_cost_allocation_service import AnimalCostAllocationService
from app.services import receipt_document_store, receipt_renderer
from app.services.receipt_service import ReceiptService
from app.utils.language import request_language
from app.services.transaction_attachment_serializer import TransactionAttachmentSerializer
from app.services.transaction_attachment_service import TransactionAttachmentService
from app.repositories.ledger_query import apply_ledger_filters
from app.repositories.period_totals_repo import LedgerTotalsRepository
from app.schemas.ledger_filters import LedgerFilters
from app.services.ledger_account_scope import LedgerAccountScopeResolver
from app.services.period_resolver import bucket_keys
from app.services.period_totals_serializer import one_dp
from app.services.request_scope import FarmScope
from app.utils.clock import farm_timestamp_for, to_farm_date, utc_now
from app.services.access_policy import (
    CUSTOMERS_ARCHIVE, CUSTOMERS_BALANCE_ADJUST, FINANCE_RECEIPT_VIEW, LEDGER_CORRECT, LEDGER_RECEIPT_PHOTO_ADD,
)
from app.repositories.customer_repo import CustomerRepository
from app.services import customer_archive_record, customer_permissions
from app.services.customer_archive_service import CustomerArchive
from app.utils.decorators import role_required, requires
from app.utils.jwt_payload import parse_public_int_id
from app.utils.api_errors import ApiError, ErrorCode, error_response
from app.utils.context import require_tenant_id


finance_bp = Blueprint('finance', __name__)


def _current_farm_id():
    value = getattr(g, 'farm_id', None)
    if value is None:
        return None
    try:
        return parse_public_int_id(str(value), 'farm_')
    except (TypeError, ValueError):
        return None


def _parse_optional_integer(value, field_name: str) -> int | None:
    if value in (None, ''):
        return None
    if isinstance(value, bool):
        raise ValueError(f'{field_name} must be a valid integer.')
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    raise ValueError(f'{field_name} must be a valid integer.')

# ==========================================
# SERIALIZERS
# ==========================================

def _serialize_customer(customer: Customer, archive_change=False) -> dict:
    """Serializes a Customer object for API responses, matching frontend keys. A list passes each one's
    ``archive_change`` (customer_archive_record.latest_changes) so it is looked up once for all."""
    if archive_change is False:
        archive_change = customer_archive_record.latest_changes([customer])[customer.id]
    return {
        'id': customer.id,
        'name': customer.name,
        'phone_number': customer.phone_number,
        'contact_person': customer.contact_person,
        'email': customer.email,
        'address': customer.address,
        'customer_type': customer.customer_type,
        'daily_contract_liters': float(getattr(customer, 'daily_contract_liters', 0.0) or 0.0),
        'agreed_rate_per_liter': float(getattr(customer, 'agreed_rate_per_liter', 0.0) or 0.0),
        'account_balance': float(getattr(customer, 'account_balance', 0.0) or 0.0),
        'is_active': (getattr(customer, 'status', None) or 'Active') == 'Active',
        # Who archived or restored the buyer last, and when; null when never recorded.
        'archive_change': archive_change,
    }

def _serialize_delivery(delivery: Delivery) -> dict:
    """Serializes a Delivery object for API responses."""
    delivery_date = getattr(delivery, 'date', None)
    amount = float(getattr(delivery, 'total_price', 0.0) or 0.0)
    return {
        'id': delivery.id,
        'liters_delivered': float(getattr(delivery, 'liters_delivered', 0.0) or 0.0),
        'personal_consumption_liters': float(getattr(delivery, 'personal_consumption_liters', 0.0) or 0.0),
        'date': delivery_date.isoformat() if delivery_date else None,
        'billable_liters': float(getattr(delivery, 'billable_liters', 0.0) or 0.0),
        'price_per_liter': float(getattr(delivery, 'price_per_liter', 0.0) or 0.0),
        'total_price': amount,
        # What the buyer owes for it, under the name the bulk answer and the ledger use.
        'amount': amount,
        'notes': getattr(delivery, 'notes', ''),
    }

def _serialize_transaction(transaction_tuple) -> dict:
    """Serializes a Transaction object for API responses."""
    if isinstance(transaction_tuple, Transaction):
        transaction = transaction_tuple
        customer_name = transaction.customer.name if transaction.customer else None
        buyer = db.session.get(Buyer, transaction.buyer_id) if transaction.buyer_id else None
        buyer_name = buyer.name if buyer else None
    else: # It's a tuple from a join
        transaction, customer_name, buyer_name = transaction_tuple

    transaction_date = getattr(transaction, 'timestamp', None)
    counterparty_name = customer_name or buyer_name or transaction.counterparty_name
    receipt = transaction.receipt
    animal_cost_allocations = transaction.animal_cost_allocations
    amount_lock_reason = LedgerCorrectionPolicy.amount_lock_reason(transaction)
    return {
        'id': transaction.id,
        # The farm day (YYYY-MM-DD) the entry belongs to; 'timestamp' is the instant.
        'date': to_farm_date(transaction_date).isoformat() if transaction_date else None,
        'timestamp': transaction_date.isoformat() if transaction_date else None,
        'item_name': transaction.item_name,
        'quantity': float(transaction.quantity) if transaction.quantity is not None else None,
        'cost_class': transaction.cost_class.value if transaction.cost_class is not None else None,
        'description': getattr(transaction, 'description', None) or 'Payment',
        'transaction_type': getattr(transaction, 'transaction_type', None) or 'CREDIT',
        'category': getattr(transaction, 'income_category', None) or getattr(transaction, 'category', None),
        'transaction_category': getattr(transaction, 'category', None),
        'reference_code': getattr(transaction, 'reference_code', None),
        'customer_id': transaction.customer_id,
        'customer_name': customer_name,
        'buyer_id': transaction.buyer_id,
        'buyer_name': buyer_name,
        'counterparty_name': counterparty_name,
        'payment_method': transaction.payment_method,
        'status': transaction.status,
        'voided_at': transaction.voided_at.isoformat() if transaction.voided_at else None,
        'voided_by': transaction.voided_by,
        'void_reason': transaction.void_reason,
        'corrected_from_transaction_id': transaction.corrected_from_transaction_id,
        'replacement_transaction_id': transaction.correction_replacement.id if transaction.correction_replacement else None,
        'farm_id': transaction.farm_id,
        'amount': float(getattr(transaction, 'amount', 0.0) or 0.0),
        # Why, how much (signed) and by whom, on an adjustment of a buyer's balance; null on every other entry.
        'adjustment': balance_adjustment_view.serialize(transaction),
        'amount_correctable': amount_lock_reason is None,
        'amount_lock_reason': amount_lock_reason,
        # Farm-local calendar buckets, so clients group without date maths.
        'bucket': bucket_keys(to_farm_date(transaction_date)),
        'animal_cost_allocations': [{
            'cow_id': allocation.cow_id,
            'cost_type': allocation.cost_type.value,
            'amount': float(allocation.amount),
            'attribution_method': allocation.attribution_method,
        } for allocation in animal_cost_allocations] if animal_cost_allocations else [],
        'attachments': [TransactionAttachmentSerializer.serialize(attachment) for attachment in transaction.attachments],
        'receipt_available': receipt is not None,
        'receipt': {
            'id': receipt.id,
            'receipt_number': receipt.receipt_number,
            'issued_at': receipt.issued_at.isoformat(),
            'status': getattr(receipt.status, 'value', receipt.status),
        } if receipt else None,
    }

# ==========================================
# ENDPOINTS
# ==========================================

@finance_bp.route('/customers', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER, Role.FARM_HAND)
def get_customers():
    """The tenant's buyers: ``status=active`` (default), ``archived`` or ``all``. ``permissions``: what the signed-in
    user may do to them (BR-067)."""
    tenant_id = require_tenant_id()

    customers = db.session.query(Customer).filter(
        Customer.tenant_id == tenant_id, CustomerArchive.list_filter(request.args.get('status')),
    ).order_by(Customer.name).all()
    archive_changes = customer_archive_record.latest_changes(customers)
    items = [_serialize_customer(c, archive_changes[c.id]) for c in customers]

    return jsonify({
        "items": items,
        "meta": {
            "page": 1,
            "pages": 1,
            "per_page": len(items) if len(items) > 0 else 20,
            "total": len(items)
        },
        # Totals decided here (BR-002); what is owed counts archived buyers whatever the filter.
        "summary": customer_balances.summary(customers, CustomerRepository.list_all(tenant_id)),
        "permissions": customer_permissions.for_current_user(),
    }), 200


@finance_bp.route('/customers/<int:customer_id>', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER, Role.FARM_HAND)
def get_customer(customer_id):
    """Returns a single customer by their ID."""
    tenant_id = require_tenant_id()

    customer = db.session.query(Customer).filter_by(id=customer_id, tenant_id=tenant_id).first()
    if not customer:
        return error_response(ErrorCode.NOT_FOUND, 'Customer not found.', status=404)

    return jsonify(_serialize_customer(customer)), 200


@finance_bp.route('/buyers', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER, Role.FARM_HAND)
def get_buyers():
    """The tenant's buyers: ``status=active`` (default), ``archived`` or ``all`` (BR-039). Restore an
    archived one with PATCH /buyers/<id> {"is_active": true}."""
    buyers = BuyerService.list_for_tenant(require_tenant_id(), request.args.get('status'))
    return jsonify([BuyerService.serialize_buyer(buyer) for buyer in buyers]), 200


@finance_bp.route('/customers/<int:customer_id>/payments', methods=['POST'])
@jwt_required()
@role_required(Role.FARMER)
def record_customer_payment(customer_id):
    """Records cash received separately from milk sales and delivery corrections."""
    tenant_id = require_tenant_id()

    data = request.get_json() or {}
    income_category = None
    if data.get('category') not in (None, ''):
        try:
            income_category = TransactionCategory(data['category'])
        except (TypeError, ValueError):
            return error_response(ErrorCode.VALIDATION_ERROR, 'Invalid income category.', status=400)
        if income_category not in {
            TransactionCategory.MILK_SALE,
            TransactionCategory.LIVESTOCK_SALE,
            TransactionCategory.OTHER_INCOME,
            TransactionCategory.OTHER,
        }:
            return error_response(ErrorCode.VALIDATION_ERROR, 'Customer payment income category must be a revenue category.', status=400)
    payment_timestamp = utc_now()
    if data.get('date'):
        try:
            payment_date = datetime.fromisoformat(data['date']).date()
            payment_timestamp = farm_timestamp_for(payment_date, payment_timestamp)
        except (TypeError, ValueError):
            return error_response(ErrorCode.VALIDATION_ERROR, 'date must be in YYYY-MM-DD format.', status=400)
    try:
        customer, transaction = PaymentService.record_customer_payment(
            tenant_id=tenant_id,
            customer_id=customer_id,
            amount=data.get('amount'),
            income_category=income_category,
            reference_code=data.get('reference_code'),
            recorded_by=get_jwt_identity(),
            description=data.get('note'),
            payment_method=data.get('payment_method'),
            timestamp=payment_timestamp,
        )
    except ValueError as exc:
        db.session.rollback()
        return error_response(ErrorCode.VALIDATION_ERROR, str(exc), status=400)
    except IntegrityError:
        db.session.rollback()
        return error_response(ErrorCode.CONFLICT, 'reference_code has already been recorded', status=409)

    return jsonify({
        'customer': _serialize_customer(customer),
        'transaction': _serialize_transaction(transaction),
    }), 201


@finance_bp.route('/customers/<int:customer_id>/adjustments/preview', methods=['GET'])
@jwt_required()
@requires(CUSTOMERS_BALANCE_ADJUST)
def preview_customer_balance_adjustment(customer_id):
    """The balance now and after an adjustment (``amount``, optional ``direction``), by the rule saving uses. Saves nothing."""
    return jsonify(BalanceAdjustmentService.preview(
        tenant_id=require_tenant_id(), customer_id=customer_id, data=request.args.to_dict())), 200


@finance_bp.route('/customers/<int:customer_id>/archive', methods=['POST'])
@jwt_required()
@requires(CUSTOMERS_ARCHIVE)
def archive_customer(customer_id):
    """Hides the buyer from lists and new deliveries; history and balance stay. A balance needs ``confirm_balance_kept``."""
    return _set_customer_archived(customer_id, archived=True)


@finance_bp.route('/customers/<int:customer_id>/restore', methods=['POST'])
@jwt_required()
@requires(CUSTOMERS_ARCHIVE)
def restore_customer(customer_id):
    """Lists the archived buyer again and lets them take deliveries."""
    return _set_customer_archived(customer_id, archived=False)


def _set_customer_archived(customer_id: int, *, archived: bool):
    customer = CustomerService.get_for_tenant(require_tenant_id(), customer_id)
    CustomerArchive.set_archived(customer, archived, request.get_json(silent=True) or {})
    db.session.commit()
    return jsonify(_serialize_customer(customer)), 200


@finance_bp.route('/customers/<int:customer_id>/adjustments', methods=['POST'])
@jwt_required()
@requires(CUSTOMERS_BALANCE_ADJUST)  # The people who may record a payment from a buyer, above.
def adjust_customer_balance(customer_id):
    """Corrects a buyer's balance, or enters an opening one, with a ledger entry that says why."""
    try:
        customer, transaction = BalanceAdjustmentService.post(
            tenant_id=require_tenant_id(), farm_id=_current_farm_id(), customer_id=customer_id,
            data=request.get_json(silent=True), user_id=int(get_jwt_identity()), ip_address=request.remote_addr)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return jsonify({'customer': _serialize_customer(customer), 'transaction': _serialize_transaction(transaction)}), 201


@finance_bp.route('/buyers/<int:buyer_id>/payments', methods=['POST'])
@jwt_required()
@role_required(Role.FARMER)
def record_buyer_payment(buyer_id):
    tenant_id = require_tenant_id()
    data = request.get_json() or {}
    try:
        result = BuyerService.allocate_payment(
            buyer_id=buyer_id,
            tenant_id=tenant_id,
            amount=data.get('amount'),
            note=data.get('note'),
            reference_code=data.get('reference_code'),
            recorded_by=int(get_jwt_identity()),
        )
    except ValueError as exc:
        db.session.rollback()
        return error_response(ErrorCode.VALIDATION_ERROR, str(exc), status=400)
    except IntegrityError:
        db.session.rollback()
        return error_response(ErrorCode.CONFLICT, 'reference_code has already been recorded', status=409)
    return jsonify({
        'buyer': BuyerService.serialize_buyer(result['buyer']),
        'transaction': _serialize_transaction(result['transaction']),
        'payment': {
            'amount': float(result['transaction'].amount),
            'applied_amount': result['applied_amount'],
            'previous_balance': result['previous_balance'],
            'current_balance': result['current_balance'],
            'allocations': result['allocations'],
        },
    }), 201


@finance_bp.route('/customers/<int:customer_id>', methods=['PATCH'])
@jwt_required()
@role_required(Role.FARMER)
def update_customer(customer_id):
    """Updates a customer's details."""
    tenant_id = require_tenant_id()

    customer = CustomerService.get_for_tenant(tenant_id, customer_id)

    data = request.get_json()
    if not data:
        return error_response(ErrorCode.VALIDATION_ERROR, 'Invalid JSON payload.', status=400)

    CustomerService.apply_update(customer, data)
    try:
        db.session.commit()
        return jsonify(_serialize_customer(customer)), 200
    except IntegrityError:
        db.session.rollback()
        return error_response(ErrorCode.CONFLICT, 'Database integrity error.', status=409)
    except Exception:
        db.session.rollback()
        current_app.logger.exception('An unexpected error occurred.')
        return error_response(ErrorCode.INTERNAL_ERROR, 'An unexpected error occurred.', status=500)


@finance_bp.route('/customers/<int:customer_id>', methods=['DELETE'])
@jwt_required()
@role_required(Role.FARMER)
def delete_customer(customer_id):
    """Deletes a customer with no history (BR-007); otherwise 409 CUSTOMER_HAS_HISTORY / CUSTOMER_HAS_BALANCE."""
    tenant_id = require_tenant_id()
    return jsonify(CustomerService.delete(tenant_id, customer_id)), 200


@finance_bp.route('/buyers', methods=['POST'])
@jwt_required()
@role_required(Role.FARMER)
def create_buyer():
    """Creates a buyer. Accepts the frontend aliases rate_per_liter and type."""
    tenant_id = require_tenant_id()
    data = request.get_json(silent=True) or {}
    try:
        buyer = BuyerService.create_buyer(
            tenant_id=tenant_id,
            name=data.get('name'),
            agreed_rate_per_liter=data.get('agreed_rate_per_liter', data.get('rate_per_liter')),
            contact=data.get('contact') or data.get('phone_number'),
            whatsapp=data.get('whatsapp'),
            buyer_type=data.get('buyer_type') or data.get('type') or 'Individual',
            farm_id=data.get('farm_id'),
            opening_balance=data.get('opening_balance'),
        )
    except DuplicateBuyerError as error:
        db.session.rollback()
        return error_response(ErrorCode.CONFLICT, str(error), status=409)
    except IntegrityError:
        db.session.rollback()
        return error_response(ErrorCode.CONFLICT, 'A buyer with this name already exists.', status=409)
    except ValueError as error:
        db.session.rollback()
        return error_response(ErrorCode.VALIDATION_ERROR, str(error), status=400)
    return jsonify(BuyerService.serialize_buyer(buyer)), 201


@finance_bp.route('/buyers/<int:buyer_id>', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER, Role.FARM_HAND)
def get_buyer(buyer_id):
    """One buyer of this tenant (archived ones too), in the same shape as GET /buyers."""
    tenant_id = require_tenant_id()
    return jsonify(BuyerService.serialize_buyer(BuyerService.get_for_tenant(tenant_id, buyer_id))), 200


# Request fields accepted by PATCH /buyers/<id>, with the frontend's aliases (as on create).
_BUYER_UPDATE_ALIASES = {
    'name': ('name',),
    'contact': ('contact', 'phone_number'),
    'whatsapp': ('whatsapp',),
    'buyer_type': ('buyer_type', 'type'),
    'agreed_rate_per_liter': ('agreed_rate_per_liter', 'rate_per_liter'),
    'is_active': ('is_active',),
    'balance': ('balance',),
    'current_balance': ('current_balance',),
    'payment_status': ('payment_status',),
}


@finance_bp.route('/buyers/<int:buyer_id>', methods=['PATCH'])
@jwt_required()
@role_required(Role.FARMER)
def update_buyer(buyer_id):
    """Updates a buyer's details. Balances and payment status come from the ledger, never the client."""
    tenant_id = require_tenant_id()
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not data:
        return error_response(ErrorCode.VALIDATION_ERROR, 'Invalid JSON payload.', status=400)
    changes = {}
    for field, aliases in _BUYER_UPDATE_ALIASES.items():
        present = [alias for alias in aliases if alias in data]
        if present:
            changes[field] = data[present[0]]
    if 'is_active' in changes and not isinstance(changes['is_active'], bool):
        return error_response(ErrorCode.VALIDATION_ERROR, 'is_active must be true or false.', status=400)
    try:
        buyer = BuyerService.update_buyer(buyer_id=buyer_id, tenant_id=tenant_id, **changes)
    except DuplicateBuyerError as error:
        db.session.rollback()
        return error_response(ErrorCode.CONFLICT, str(error), status=409)
    except IntegrityError:
        db.session.rollback()
        return error_response(ErrorCode.CONFLICT, 'A buyer with this name already exists.', status=409)
    except ValueError as error:
        db.session.rollback()
        return error_response(ErrorCode.VALIDATION_ERROR, str(error), status=400)
    return jsonify(BuyerService.serialize_buyer(buyer)), 200


@finance_bp.route('/deliveries', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER, Role.FARM_HAND)
def get_deliveries():
    """Returns a list of deliveries, optionally filtered by customer_id."""
    tenant_id = require_tenant_id()

    customer_id = request.args.get('customer_id', type=int)
    if not customer_id:
        return error_response(ErrorCode.VALIDATION_ERROR, 'customer_id query parameter is required.', status=400)

    deliveries = db.session.query(Delivery).filter_by(tenant_id=tenant_id, customer_id=customer_id).order_by(Delivery.date.desc()).all()
    items = [_serialize_delivery(d) for d in deliveries]

    return jsonify({
        "items": items,
        "meta": {
            "page": 1,
            "pages": 1,
            "per_page": len(items) if len(items) > 0 else 20,
            "total": len(items)
        }
    }), 200


@finance_bp.route('/deliveries/form', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER, Role.FARM_HAND)
def single_delivery_form():
    """What the single delivery form shows for one buyer and day, before saving."""
    return jsonify(DeliveryForm.for_one(
        require_tenant_id(), request.args.get('customer_id'), request.args.get('date'))), 200


@finance_bp.route('/deliveries/preview', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER, Role.FARM_HAND)
def preview_delivery():
    """The amount and the new balance of one delivery, without saving it."""
    return jsonify(DeliveryPreview.of(require_tenant_id(), request.args)), 200


@finance_bp.route('/ledger', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER, Role.FARM_HAND)
def get_ledger():
    """
    Return ledger entries and authoritative accounting summaries for one scope.

    Account scope can be selected explicitly with account_type/account_id (or
    legacy customer_id), or by matching customer/buyer names with search_query.
    """
    scope = FarmScope.from_request()
    filters = LedgerFilters.from_args(request.args)
    accounts = LedgerAccountScopeResolver.resolve(scope, filters)
    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', 20, type=int)
    tenant_id, farm_id = scope.tenant_id, scope.farm_id
    customer_ids, buyer_ids = accounts.customer_ids, accounts.buyer_ids

    query = db.session.query(
        Transaction,
        Customer.name.label('customer_name'),
        Buyer.name.label('buyer_name'),
    ).outerjoin(
        Customer, Transaction.customer_id == Customer.id
    ).outerjoin(
        Buyer, Transaction.buyer_id == Buyer.id
    )
    query = apply_ledger_filters(query, scope, filters, accounts)

    paginated_transactions = query.order_by(Transaction.timestamp.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    items = [_serialize_transaction(t_tuple) for t_tuple in paginated_transactions.items]

    # KPI cards: the same filter builder and classification as the period totals.
    totals = LedgerTotalsRepository.totals(scope, filters, accounts)
    total_income, total_costs = totals.income, totals.expenses
    transaction_count = totals.count
    total_amount_paid = db.session.query(func.coalesce(func.sum(func.abs(Transaction.amount)), 0)).filter(
        Transaction.transaction_type == TransactionType.PAYMENT,
        Transaction.status == TransactionStatus.POSTED.value,
    )
    total_amount_paid = apply_ledger_filters(total_amount_paid, scope, filters, accounts).scalar() or Decimal('0')

    customer_balances = db.session.query(
        func.coalesce(func.sum(case((Customer.account_balance > 0, Customer.account_balance), else_=0)), 0),
        func.coalesce(func.sum(case((Customer.account_balance < 0, -Customer.account_balance), else_=0)), 0),
    ).filter(Customer.tenant_id == tenant_id)
    if customer_ids is not None:
        customer_balances = customer_balances.filter(Customer.id.in_(customer_ids)) if customer_ids else customer_balances.filter(False)
    customer_receivables, customer_credit = customer_balances.one()

    buyer_receivables = db.session.query(
        func.coalesce(func.sum(SalesLedger.outstanding_sql()), 0)
    ).join(Buyer, Buyer.id == SalesLedger.buyer_id).filter(
        SalesLedger.tenant_id == tenant_id,
        Buyer.tenant_id == tenant_id,
    )
    if farm_id is not None:
        buyer_receivables = buyer_receivables.filter(Buyer.farm_id == farm_id)
    if buyer_ids is not None:
        buyer_receivables = buyer_receivables.filter(Buyer.id.in_(buyer_ids)) if buyer_ids else buyer_receivables.filter(False)
    buyer_receivables = buyer_receivables.scalar() or Decimal('0')
    outstanding_receivables = customer_receivables + buyer_receivables

    return jsonify({
        "items": items,
        "summary": {
            "recognized_sales": float(total_income),
            "outstanding_receivables": float(outstanding_receivables),
            "customer_credit": float(customer_credit),
            "posted_costs": float(total_costs),
            "total_amount_paid": float(total_amount_paid),
            "net_profit": float(total_income - total_costs),
            # Net profit ÷ recognized sales as a 1-dp string ("68.7"); null when sales are 0.
            "profit_margin_pct": one_dp(totals.margin_pct),
            "ledger_records": transaction_count,
            "total_income": float(total_income),
            "total_costs": float(total_costs),
            "total_profit": float(total_income - total_costs),
            "transaction_count": transaction_count,
        },
        "summary_scope": {
            "mode": accounts.mode,
            "account_type": filters.account_type,
            "account_id": filters.account_id,
            "search_query": filters.search,
            "typo_matched": accounts.typo_matched,
            "matched_names": accounts.matched_names,
            "matched_customer_ids": customer_ids,
            "matched_buyer_ids": buyer_ids,
            "customer_balance_scope": "tenant",
        },
        "meta": {
            "page": paginated_transactions.page,
            "pages": paginated_transactions.pages,
            "per_page": paginated_transactions.per_page,
            "total": paginated_transactions.total
        }
    }), 200


@finance_bp.route('/ledger', methods=['POST'])
@jwt_required()
@role_required(Role.FARMER, Role.FARM_HAND)
def create_ledger_entry():
    """Records money entering or leaving the farm."""
    tenant_id = require_tenant_id()

    data = request.get_json() or {}
    try:
        transaction_type = TransactionType(data.get('transaction_type'))
    except (TypeError, ValueError):
        return error_response(ErrorCode.VALIDATION_ERROR, 'transaction_type must be Revenue or Expense.', status=400)

    if transaction_type not in (TransactionType.REVENUE, TransactionType.EXPENSE):
        return error_response(ErrorCode.VALIDATION_ERROR, 'Ledger entries must be Revenue or Expense.', status=400)

    try:
        category = TransactionCategory(data.get('category'))
    except (TypeError, ValueError):
        return error_response(ErrorCode.VALIDATION_ERROR, 'Invalid transaction category.', status=400)

    if category not in ledger_category_policy.categories_for(transaction_type):
        return error_response(ErrorCode.VALIDATION_ERROR, f'{category.value} is not valid for {transaction_type.value} records.', status=400)

    cost_class = None
    if data.get('cost_class') not in (None, ''):
        try:
            cost_class = CostClass(data['cost_class'])
        except (TypeError, ValueError):
            return error_response(ErrorCode.VALIDATION_ERROR, 'cost_class must be COGS, CUSTOMER_ACQUISITION, OPERATING, CAPITAL, '
                         'production_cost, operating_cost, customer_acquisition, or capital_expenditure.', status=400)
    if transaction_type == TransactionType.REVENUE and cost_class is not None:
        return error_response(ErrorCode.VALIDATION_ERROR, 'cost_class is only valid for expense records.', status=400)
    if transaction_type == TransactionType.EXPENSE and cost_class is None:
        cost_class = ledger_category_policy.default_cost_class(category)

    try:
        amount = Decimal(str(data.get('amount')))
    except (InvalidOperation, TypeError, ValueError):
        return error_response(ErrorCode.VALIDATION_ERROR, 'amount must be a valid number.', status=400)
    if not amount.is_finite() or amount <= 0:
        return error_response(ErrorCode.VALIDATION_ERROR, 'amount must be greater than 0.', status=400)

    customer = None
    buyer = None
    try:
        customer_id = _parse_optional_integer(data.get('customer_id'), 'customer_id')
        buyer_id = _parse_optional_integer(data.get('buyer_id'), 'buyer_id')
    except ValueError as exc:
        return error_response(ErrorCode.VALIDATION_ERROR, str(exc), status=400)
    if customer_id is not None:
        customer = db.session.query(Customer).filter_by(
            id=customer_id, tenant_id=tenant_id
        ).first()
        if not customer:
            return error_response(ErrorCode.NOT_FOUND, 'Customer not found.', status=404)
    if buyer_id is not None:
        buyer = db.session.query(Buyer).filter_by(
            id=buyer_id, tenant_id=tenant_id
        ).first()
        if not buyer:
            return error_response(ErrorCode.NOT_FOUND, 'Buyer not found.', status=404)
    if customer and buyer:
        return error_response(ErrorCode.VALIDATION_ERROR, 'Choose either a customer or a buyer, not both.', status=400)
    if transaction_type == TransactionType.EXPENSE and (customer or buyer):
        return error_response(ErrorCode.VALIDATION_ERROR, 'Expense records must use paid_to instead of a customer or buyer.', status=400)
    if transaction_type == TransactionType.REVENUE and (customer or buyer):
        return error_response(ErrorCode.VALIDATION_ERROR, 'Customer and buyer payments must be recorded through their payment endpoints, not as revenue.', status=400)

    supplied_counterparty = (
        data.get('paid_to')
        if transaction_type == TransactionType.EXPENSE
        else data.get('income_source')
    )
    counterparty_name = str(supplied_counterparty).strip() if supplied_counterparty else None
    item_name = str(data.get('item_name') or '').strip()
    quantity = None
    if data.get('quantity') not in (None, ''):
        try:
            quantity = Decimal(str(data.get('quantity')))
        except (InvalidOperation, TypeError, ValueError):
            return error_response(ErrorCode.VALIDATION_ERROR, 'quantity must be a valid number.', status=400)
        if not quantity.is_finite() or quantity <= 0:
            return error_response(ErrorCode.VALIDATION_ERROR, 'quantity must be greater than 0.', status=400)
    if transaction_type == TransactionType.EXPENSE and not counterparty_name:
        return error_response(ErrorCode.VALIDATION_ERROR, 'paid_to is required for an expense record.', status=400)
    if transaction_type == TransactionType.REVENUE and item_name:
        return error_response(ErrorCode.VALIDATION_ERROR, 'item_name is only valid for expense records.', status=400)
    if transaction_type == TransactionType.REVENUE and quantity is not None:
        return error_response(ErrorCode.VALIDATION_ERROR, 'quantity is only valid for expense records.', status=400)
    if transaction_type == TransactionType.REVENUE and not (customer or buyer or counterparty_name):
        return error_response(ErrorCode.VALIDATION_ERROR, 'A customer, buyer, or income_source is required for an income record.', status=400)

    animal_ids = data.get('animal_ids')
    if animal_ids is None:
        animal_ids = data.get('animal_id')
        if animal_ids is not None:
            animal_ids = [animal_ids]
    animal_cost_type = data.get('animal_cost_type')
    if (animal_ids is None) != (animal_cost_type is None):
        return error_response(ErrorCode.VALIDATION_ERROR, 'animal_ids and animal_cost_type must be provided together.', status=400)
    if animal_ids is not None and transaction_type != TransactionType.EXPENSE:
        return error_response(ErrorCode.VALIDATION_ERROR, 'Only expense records can be allocated to animals.', status=400)
    if animal_ids is not None:
        try:
            animal_ids = [int(animal_id) for animal_id in animal_ids]
        except (TypeError, ValueError):
            return error_response(ErrorCode.VALIDATION_ERROR, 'animal_ids must contain valid integers.', status=400)
        if not animal_ids:
            return error_response(ErrorCode.VALIDATION_ERROR, 'At least one animal must be selected.', status=400)

    timestamp = utc_now()
    if data.get('date'):
        try:
            entered_date = datetime.fromisoformat(data['date']).date()
            timestamp = farm_timestamp_for(entered_date, timestamp)
        except (TypeError, ValueError):
            return error_response(ErrorCode.VALIDATION_ERROR, 'date must be in YYYY-MM-DD format.', status=400)

    transaction = Transaction(
        tenant_id=tenant_id,
        farm_id=_current_farm_id(),
        customer_id=customer.id if customer else None,
        buyer_id=buyer.id if buyer else None,
        transaction_type=transaction_type,
        category=category,
        amount=amount,
        item_name=item_name[:120] if item_name else None,
        quantity=quantity,
        cost_class=cost_class,
        description=(data.get('description') or '').strip() or None,
        counterparty_name=counterparty_name[:120] if counterparty_name else None,
        payment_method=(data.get('payment_method') or '').strip()[:30] or None,
        reference_code=(data.get('reference_code') or '').strip() or None,
        timestamp=timestamp,
        recorded_by=get_jwt_identity(),
        status=TransactionStatus.POSTED.value,
        posted_at=utc_now(),
        posted_by=get_jwt_identity(),
    )

    try:
        db.session.add(transaction)
        db.session.flush()
        if animal_ids is not None:
            allocations = AnimalCostAllocationService().create_for_transaction(
                tenant_id=tenant_id,
                cow_ids=animal_ids,
                cost_type=animal_cost_type,
                transaction=transaction,
            )
            transaction.animal_cost_allocations = allocations
        if transaction_type == TransactionType.REVENUE:
            ReceiptService.issue(
                transaction,
                issued_by=int(get_jwt_identity()),
                farm_id=_current_farm_id(),
                ip_address=request.remote_addr,
            )
        db.session.commit()
    except ValueError as exc:
        db.session.rollback()
        return error_response(ErrorCode.VALIDATION_ERROR, str(exc), status=400)
    except IntegrityError:
        db.session.rollback()
        return error_response(ErrorCode.CONFLICT, 'reference_code has already been recorded.', status=409)

    return jsonify(_serialize_transaction(transaction)), 201


def _correction_refused(exc):
    """The answer to a ledger correction that was not made; nothing of it is kept."""
    db.session.rollback()
    if isinstance(exc, IntegrityError):
        return error_response(ErrorCode.CONFLICT, 'The transaction was corrected concurrently. Refresh and try again.', status=409)
    if str(exc) == 'Transaction not found.':
        return error_response(ErrorCode.NOT_FOUND, str(exc), status=404)
    return error_response(ErrorCode.UNPROCESSABLE, str(exc), status=422)


@finance_bp.route('/transactions/<int:transaction_id>/void-and-replace', methods=['POST'])
@finance_bp.route('/transactions/<int:transaction_id>/corrections', methods=['POST'])
@jwt_required()
@requires(LEDGER_CORRECT)
def void_and_replace_expense_transaction(transaction_id):
    """Correct an income or expense entry (category, cost class, amount), or a buyer's payment (amount, date,
    reference), without deleting the posted record."""
    tenant_id = require_tenant_id()

    data = request.get_json() or {}
    replacement_data = data.get('replacement')
    if replacement_data is None:
        replacement_data = {}
    if not isinstance(replacement_data, dict):
        return error_response(ErrorCode.VALIDATION_ERROR, 'replacement must be an object.', status=400)
    try:
        original, replacement = LedgerCorrectionService.void_and_replace(
            tenant_id=tenant_id,
            transaction_id=transaction_id,
            void_reason=data.get('void_reason'),
            corrected_by=int(get_jwt_identity()),
            category=replacement_data.get('category'),
            cost_class=replacement_data.get('cost_class'),
            amount=replacement_data.get('amount'),
            day=replacement_data.get('date'),
            reference_code=replacement_data.get('reference_code'),
            ip_address=request.remote_addr,
        )
        db.session.commit()
    except (ValueError, IntegrityError) as exc:
        return _correction_refused(exc)

    answer = {
        'voided_transaction': _serialize_transaction(original),
        'replacement_transaction': _serialize_transaction(replacement),
    }
    if replacement.customer_id is not None and replacement.transaction_type == TransactionType.PAYMENT:
        answer['customer'] = _serialize_customer(replacement.customer)
    return jsonify(answer), 201


@finance_bp.route('/transactions/<int:transaction_id>/cancel', methods=['POST'])
@jwt_required()
@requires(LEDGER_CORRECT)
def cancel_customer_payment(transaction_id):
    """A buyer's payment that never happened: voided with the reason, and the buyer owes its amount again."""
    data = request.get_json(silent=True) or {}
    try:
        original, customer = PaymentCorrectionService.cancel(
            tenant_id=require_tenant_id(), transaction_id=transaction_id, void_reason=data.get('void_reason'),
            cancelled_by=int(get_jwt_identity()), ip_address=request.remote_addr)
        db.session.commit()
    except (ValueError, IntegrityError) as exc:
        return _correction_refused(exc)
    return jsonify({'voided_transaction': _serialize_transaction(original), 'customer': _serialize_customer(customer)}), 200


@finance_bp.route('/transactions/<int:transaction_id>/convert-to-payment', methods=['POST'])
@jwt_required()
@requires(LEDGER_CORRECT)
def convert_income_to_customer_payment(transaction_id):
    """Income that names a buyer becomes that buyer's payment: the entry is voided and the balance goes down."""
    data = request.get_json(silent=True) or {}
    try:
        original, replacement = LedgerCorrectionService.reclassify_customer_revenue_as_payment(
            tenant_id=require_tenant_id(), transaction_id=transaction_id, payment_reference=data.get('reference_code'),
            corrected_by=int(get_jwt_identity()), ip_address=request.remote_addr)
        db.session.commit()
    except (ValueError, IntegrityError) as exc:
        return _correction_refused(exc)
    return jsonify({
        'voided_transaction': _serialize_transaction(original),
        'replacement_transaction': _serialize_transaction(replacement),
        'customer': _serialize_customer(replacement.customer),
    }), 201


@finance_bp.route('/categories', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER, Role.FARM_HAND)
def ledger_categories():
    """Categories a ledger entry may use, and each expense category's default cost class."""
    return jsonify(ledger_category_policy.catalogue()), 200


@finance_bp.route('/transactions/<int:transaction_id>/attachments', methods=['POST'])
@jwt_required()
@requires(LEDGER_RECEIPT_PHOTO_ADD)
def upload_transaction_attachment(transaction_id):
    attachment = TransactionAttachmentService.upload(
        require_tenant_id(), transaction_id, request.files.get('file'), uploaded_by=int(get_jwt_identity()),
    )
    return jsonify(TransactionAttachmentSerializer.serialize(attachment)), 201


@finance_bp.route('/transactions/<int:transaction_id>/attachments/<int:attachment_id>', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER, Role.FARM_HAND)
def download_transaction_attachment(transaction_id, attachment_id):
    attachment, content = TransactionAttachmentService.open(require_tenant_id(), transaction_id, attachment_id)
    response = send_file(
        io.BytesIO(content), mimetype=attachment.content_type,
        download_name=attachment.original_filename or os.path.basename(attachment.stored_path),
    )
    response.headers['Cache-Control'] = 'private, no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@finance_bp.route('/transactions/<int:transaction_id>/receipt', methods=['POST'])
@jwt_required()
@role_required(Role.FARMER, Role.FARM_HAND)
def issue_transaction_receipt(transaction_id):
    tenant_id = require_tenant_id()
    transaction = Transaction.query.filter_by(id=transaction_id, tenant_id=tenant_id).first()
    if not transaction:
        return error_response(ErrorCode.NOT_FOUND, 'Transaction not found.', status=404)
    try:
        receipt = ReceiptService.issue(
            transaction,
            issued_by=int(get_jwt_identity()),
            farm_id=_current_farm_id(),
            ip_address=request.remote_addr,
        )
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        transaction = Transaction.query.filter_by(id=transaction_id, tenant_id=tenant_id).first()
        if not transaction or not transaction.receipt:
            return error_response(ErrorCode.CONFLICT, 'Receipt issuance conflict.', status=409)
        receipt = transaction.receipt
    except ValueError as exc:
        db.session.rollback()
        return error_response(ErrorCode.UNPROCESSABLE, str(exc), status=422)
    return jsonify(ReceiptService.serialize(receipt)), 200


@finance_bp.route('/receipts/<int:receipt_id>', methods=['GET'])
@jwt_required()
@requires(FINANCE_RECEIPT_VIEW)
def get_receipt(receipt_id):
    tenant_id = require_tenant_id()
    receipt = ReceiptService.get_for_tenant(receipt_id, tenant_id)
    if not receipt:
        return error_response(ErrorCode.NOT_FOUND, 'Receipt not found.', status=404)
    ReceiptService.record_access(receipt, 'VIEWED', int(get_jwt_identity()), request.remote_addr)
    db.session.commit()
    return jsonify(ReceiptService.serialize(receipt)), 200


# The preview is shown in a sandboxed iframe (srcdoc) in the app: no scripts, nothing fetched, only
# the inline style and the data: images the template carries.
_PREVIEW_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'; sandbox"


def _receipt_pdf_response(receipt, copy):
    response = send_file(io.BytesIO(copy.content), mimetype='application/pdf', as_attachment=True,
                         download_name=receipt_renderer.download_name(receipt))
    response.headers['Cache-Control'] = 'private, no-store'
    response.headers['Content-Language'] = copy.language
    return response


def _receipt_html_response(html, language):
    response = make_response(html)
    response.mimetype = 'text/html'
    response.headers['Content-Language'] = language
    # Revalidated every time (a void changes it); 304 when nothing changed.
    response.headers['Cache-Control'] = 'private, no-cache'
    response.headers['Vary'] = 'Authorization, Cookie, Accept-Language'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Content-Security-Policy'] = _PREVIEW_CSP
    response.add_etag()
    return response.make_conditional(request)


@finance_bp.route('/receipts/<int:receipt_id>/pdf', methods=['GET'])
@jwt_required()
@requires(FINANCE_RECEIPT_VIEW)
def download_receipt_pdf(receipt_id):
    """The customer copy as a PDF. ``?purpose=share`` when the app sends it on (WhatsApp, the share
    sheet): audited as SHARED instead of DOWNLOADED."""
    receipt = ReceiptService.get_for_tenant(receipt_id, require_tenant_id())
    if not receipt:
        return error_response(ErrorCode.NOT_FOUND, 'Receipt not found.', status=404)
    user_id = int(get_jwt_identity())
    copy = receipt_document_store.copy_for(receipt, request_language(request), user_id)
    action = 'SHARED' if request.args.get('purpose') == 'share' else 'DOWNLOADED'
    ReceiptService.record_access(receipt, action, user_id, request.remote_addr, copy.audit_details())
    db.session.commit()
    return _receipt_pdf_response(receipt, copy)


@finance_bp.route('/receipts/<int:receipt_id>/preview', methods=['GET'])
@jwt_required()
@requires(FINANCE_RECEIPT_VIEW)
def preview_receipt(receipt_id):
    """The customer copy as the HTML page its PDF is printed from (same template, same view), so the
    app shows exactly what the customer gets."""
    receipt = ReceiptService.get_for_tenant(receipt_id, require_tenant_id())
    if not receipt:
        return error_response(ErrorCode.NOT_FOUND, 'Receipt not found.', status=404)
    language = request_language(request)
    html = receipt_renderer.html(receipt, language)
    ReceiptService.record_access(receipt, 'PREVIEWED', int(get_jwt_identity()), request.remote_addr,
                                 {'language': language, 'variant': receipt.status})
    db.session.commit()
    return _receipt_html_response(html, language)


@finance_bp.route('/receipts/<int:receipt_id>/void', methods=['POST'])
@jwt_required()
@role_required(Role.FARMER)
def void_receipt(receipt_id):
    tenant_id = require_tenant_id()
    receipt = ReceiptService.get_for_tenant(receipt_id, tenant_id)
    if not receipt:
        return error_response(ErrorCode.NOT_FOUND, 'Receipt not found.', status=404)
    try:
        ReceiptService.void(
            receipt,
            (request.get_json() or {}).get('void_reason'),
            int(get_jwt_identity()),
            request.remote_addr,
        )
        db.session.commit()
    except ValueError as exc:
        db.session.rollback()
        return error_response(ErrorCode.UNPROCESSABLE, str(exc), status=422)
    return jsonify(ReceiptService.serialize(receipt)), 200


@finance_bp.route('/receipts/<int:receipt_id>/audit', methods=['GET'])
@jwt_required()
@role_required(Role.FARMER)
def get_receipt_audit(receipt_id):
    tenant_id = require_tenant_id()
    receipt = ReceiptService.get_for_tenant(receipt_id, tenant_id)
    if not receipt:
        return error_response(ErrorCode.NOT_FOUND, 'Receipt not found.', status=404)
    logs = ReceiptAuditLog.query.filter_by(tenant_id=tenant_id, receipt_id=receipt.id).order_by(ReceiptAuditLog.id).all()
    return jsonify({'items': [{
        'id': log.id,
        'action': log.action,
        'performed_by': log.performed_by,
        'ip_address': log.ip_address,
        'details': log.details,
        'created_at': log.created_at.isoformat(),
    } for log in logs]}), 200


@finance_bp.route('/customers', methods=['POST'])
@jwt_required()
@role_required(Role.FARMER)
def create_customer():
    """Creates a new customer record."""
    tenant_id = require_tenant_id()

    data = request.get_json()
    if not data:
        return error_response(ErrorCode.VALIDATION_ERROR, 'Invalid JSON payload.', status=400)

    name = data.get('name')
    phone_number = data.get('phone_number')

    if not name or not phone_number:
        return error_response(ErrorCode.VALIDATION_ERROR, 'name and phone_number are required.', status=400)

    # Check for existing customer with the same phone number for this tenant
    existing_customer = db.session.query(Customer).filter_by(tenant_id=tenant_id, phone_number=phone_number).first()
    if existing_customer:
        return error_response(ErrorCode.CONFLICT, f'A customer with phone number {phone_number} already exists.', status=409)

    try:
        new_customer = CustomerService.new(tenant_id, data)
        db.session.commit()
        return jsonify(_serialize_customer(new_customer)), 201
    except ApiError:
        db.session.rollback()
        raise
    except IntegrityError:
        db.session.rollback()
        return error_response(ErrorCode.CONFLICT, 'A customer with this phone number already exists.', status=409)
    except Exception:
        db.session.rollback()
        current_app.logger.exception('An unexpected error occurred.')
        return error_response(ErrorCode.INTERNAL_ERROR, 'An unexpected error occurred.', status=500)

def _ask_first(customer, day, liters, data, *, replaces=None):
    """The bulk route's questions, for the one delivery of this request."""
    ask_first(customer.tenant_id, day, [ProposedDelivery(customer, liters, is_confirmed(data, CONFIRM_REPEAT))],
              over_available_confirmed=is_confirmed(data, CONFIRM_OVER_AVAILABLE), replaces=replaces)


@finance_bp.route('/deliveries', methods=['POST'])
@jwt_required()
@role_required(Role.FARMER, Role.FARM_HAND)
def create_delivery():
    """Creates a new delivery record, updates customer balance, and logs a transaction."""
    tenant_id = require_tenant_id()

    current_user_id = get_jwt_identity()

    data = request.get_json()
    if not data:
        return error_response(ErrorCode.VALIDATION_ERROR, 'Invalid JSON payload.', status=400)

    customer_id = data.get('customer_id')
    date_str = data.get('date')
    liters_delivered_raw = data.get('liters_delivered')
    personal_consumption_liters_raw = data.get('personal_consumption_liters', 0)
    notes = data.get('notes', '')

    # Input validation
    if not customer_id:
        return error_response(ErrorCode.VALIDATION_ERROR, 'customer_id is required.', status=400)
    if not date_str:
        return error_response(ErrorCode.VALIDATION_ERROR, 'date is required.', status=400)
    if liters_delivered_raw is None:
        return error_response(ErrorCode.VALIDATION_ERROR, 'customer_id, date, and liters_delivered are required.', status=400)

    try:
        customer_id = int(customer_id)
        liters_delivered = Decimal(str(liters_delivered_raw))
        personal_consumption_liters = Decimal(str(personal_consumption_liters_raw))

        if liters_delivered <= 0:
            return error_response(ErrorCode.VALIDATION_ERROR, 'liters_delivered must be greater than 0.', status=400)
        if personal_consumption_liters < 0:
            return error_response(ErrorCode.VALIDATION_ERROR, 'personal_consumption_liters cannot be negative.', status=400)
        if personal_consumption_liters > liters_delivered:
            return error_response(ErrorCode.VALIDATION_ERROR, 'personal_consumption_liters cannot exceed liters_delivered.', status=400)
    except (TypeError, ValueError, ArithmeticError):
        return error_response(ErrorCode.VALIDATION_ERROR, 'customer_id, liters_delivered, and personal_consumption_liters must be valid numbers.', status=400)

    try:
        delivery_date = datetime.fromisoformat(date_str).date()
    except ValueError:
        return error_response(ErrorCode.VALIDATION_ERROR, 'date must be in YYYY-MM-DD format.', status=400)

    customer = db.session.query(Customer).filter_by(id=customer_id, tenant_id=tenant_id).with_for_update().first()
    if not customer:
        return error_response(ErrorCode.NOT_FOUND, 'Customer not found.', status=404)
    CustomerArchive.refuse_new_delivery(customer)

    price = DeliveryPrice.of(customer, liters_delivered, personal_consumption_liters)

    try:
        _ask_first(customer, delivery_date, liters_delivered, data)
        delivery = DeliveryService.record(customer, price, day=delivery_date, notes=notes, user_id=current_user_id,
                                          farm_id=_current_farm_id())
        db.session.commit()
        return jsonify(_serialize_delivery(delivery)), 201
    except ApiError:
        db.session.rollback()  # Also frees the Idempotency-Key for the confirmed request.
        raise
    except IntegrityError:
        db.session.rollback()
        return error_response(ErrorCode.CONFLICT, 'Database integrity error.', status=409)
    except Exception:
        db.session.rollback()
        current_app.logger.exception('An unexpected error occurred.')
        return error_response(ErrorCode.INTERNAL_ERROR, 'An unexpected error occurred.', status=500)


@finance_bp.route('/deliveries/<int:delivery_id>', methods=['PATCH'])
@jwt_required()
@role_required(Role.FARMER)
def update_delivery(delivery_id):
    """Updates an existing delivery record and adjusts financial records accordingly."""
    tenant_id = require_tenant_id()

    current_user_id = get_jwt_identity()
    data = request.get_json()
    if not data:
        return error_response(ErrorCode.VALIDATION_ERROR, 'Invalid JSON payload.', status=400)

    delivery = db.session.query(Delivery).filter_by(id=delivery_id, tenant_id=tenant_id).first()
    if not delivery:
        return error_response(ErrorCode.NOT_FOUND, 'Delivery not found.', status=404)

    try:
        with db.session.begin_nested():
            # Re-fetch with lock inside the transaction
            delivery = db.session.query(Delivery).filter_by(id=delivery_id, tenant_id=tenant_id).with_for_update().first()
            if not delivery:
                raise FileNotFoundError("Delivery not found inside transaction.")

            customer = db.session.query(Customer).filter_by(id=delivery.customer_id, tenant_id=tenant_id).with_for_update().first()
            if not customer:
                raise FileNotFoundError("Associated customer not found.")

            old_total_price = delivery.total_price

            # What the delivery would become; nothing is changed until it is accepted and confirmed.
            day, liters, personal_liters = delivery.date, delivery.liters_delivered, delivery.personal_consumption_liters
            if 'date' in data and data['date']:
                try:
                    day = datetime.fromisoformat(data['date']).date()
                except ValueError:
                    raise ValueError('date must be in YYYY-MM-DD format.')

            if 'liters_delivered' in data:
                liters = Decimal(str(data['liters_delivered']))

            if 'personal_consumption_liters' in data:
                personal_liters = Decimal(str(data['personal_consumption_liters']))

            if liters <= 0:
                raise ValueError('liters_delivered must be greater than 0.')
            if personal_liters < 0:
                raise ValueError('personal_consumption_liters cannot be negative.')
            if personal_liters > liters:
                raise ValueError('personal_consumption_liters cannot exceed liters_delivered.')

            billable_liters = liters - personal_liters
            if billable_liters > 0 and delivery.price_per_liter <= 0:
                raise ValueError('Billable deliveries must have a positive price_per_liter.')

            if (day, liters) != (delivery.date, delivery.liters_delivered):
                _ask_first(customer, day, liters, data, replaces=delivery)

            new_total_price = billable_liters * delivery.price_per_liter
            delivery.date = day
            delivery.liters_delivered = liters
            delivery.personal_consumption_liters = personal_liters
            delivery.billable_liters = billable_liters
            delivery.total_price = new_total_price
            if 'notes' in data:
                delivery.notes = data.get('notes', '')

            price_adjustment = new_total_price - old_total_price

            if not price_adjustment.is_zero():
                customer.account_balance = (customer.account_balance or Decimal('0.0')) + price_adjustment

                adjustment_transaction = Transaction(
                    tenant_id=tenant_id, farm_id=_current_farm_id(), customer_id=customer.id,
                    transaction_type=TransactionType.DEBIT if price_adjustment > 0 else TransactionType.CREDIT,
                    category=TransactionCategory.MILK_SALE, amount=abs(price_adjustment),
                    description=f"Adjustment for delivery #{delivery.id} on {delivery.date.isoformat()}",
                    timestamp=utc_now(), recorded_by=current_user_id
                )
                db.session.add(adjustment_transaction)

        db.session.commit()
        return jsonify(_serialize_delivery(delivery)), 200

    except ApiError:
        db.session.rollback()
        raise
    except FileNotFoundError as e:
        db.session.rollback()
        return error_response(ErrorCode.NOT_FOUND, str(e), status=404)
    except ValueError as e:
        db.session.rollback()
        return error_response(ErrorCode.VALIDATION_ERROR, str(e), status=400)
    except (TypeError, ArithmeticError):
        db.session.rollback()
        return error_response(ErrorCode.VALIDATION_ERROR, 'Invalid numeric values for delivery details.', status=400)
    except IntegrityError:
        db.session.rollback()
        return error_response(ErrorCode.CONFLICT, 'Database integrity error.', status=409)
    except Exception as e:
        db.session.rollback()
        return error_response(ErrorCode.INTERNAL_ERROR, 'An unexpected error occurred during update.', status=500)


@finance_bp.route('/deliveries/<int:delivery_id>', methods=['DELETE'])
@jwt_required()
@role_required(Role.FARMER)
def delete_delivery(delivery_id):
    """Deletes a delivery record and reverses the financial impact."""
    tenant_id = require_tenant_id()

    current_user_id = get_jwt_identity()

    # Quick check before starting a transaction
    delivery = db.session.query(Delivery).filter_by(id=delivery_id, tenant_id=tenant_id).first()
    if not delivery:
        return error_response(ErrorCode.NOT_FOUND, 'Delivery not found.', status=404)

    try:
        with db.session.begin_nested():
            # Re-fetch with lock inside the transaction
            delivery = db.session.query(Delivery).filter_by(id=delivery_id, tenant_id=tenant_id).with_for_update().first()
            if not delivery:
                raise FileNotFoundError("Delivery not found inside transaction.")

            customer = db.session.query(Customer).filter_by(id=delivery.customer_id, tenant_id=tenant_id).with_for_update().first()
            if not customer:
                raise FileNotFoundError("Associated customer not found.")

            reversal_amount = delivery.total_price

            if not reversal_amount.is_zero():
                customer.account_balance = (customer.account_balance or Decimal('0.0')) - reversal_amount

                reversal_transaction = Transaction(
                    tenant_id=tenant_id, farm_id=_current_farm_id(), customer_id=customer.id,
                    transaction_type=TransactionType.CREDIT,
                    category=TransactionCategory.MILK_SALE, amount=reversal_amount,
                    description=f"Reversal for deleted delivery #{delivery.id} on {delivery.date.isoformat()}",
                    timestamp=utc_now(), recorded_by=current_user_id
                )
                db.session.add(reversal_transaction)

            db.session.delete(delivery)

        db.session.commit()
        return jsonify({'message': 'Delivery deleted and financial records reversed successfully.'}), 200

    except FileNotFoundError as e:
        db.session.rollback()
        return error_response(ErrorCode.NOT_FOUND, str(e), status=404)
    except ApiError:
        db.session.rollback()
        raise
    except IntegrityError:
        db.session.rollback()
        return error_response(ErrorCode.CONFLICT, 'Database integrity error during reversal.', status=409)
    except Exception as e:
        db.session.rollback()
        return error_response(ErrorCode.INTERNAL_ERROR, 'An unexpected error occurred during deletion.', status=500)
