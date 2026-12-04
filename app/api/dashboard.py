from decimal import Decimal

from flask import Blueprint, jsonify, current_app
from flask_jwt_extended import jwt_required
from sqlalchemy import func

from app import db
from app.services.finance_service import FinanceService
from app.models.supply import InventoryItem, InventoryTransaction, MilkLog
from app.repositories.milk_disposition_repo import MilkInventoryRepository
from app.repositories.supply_repo import MilkRepository
from app.utils.clock import farm_day_bounds, farm_today
from app.utils.api_errors import ErrorCode, error_response
from app.utils.context import require_tenant_id

dashboard_bp = Blueprint('dashboard', __name__)


@dashboard_bp.route('/api/v1/dashboard/summary', methods=['GET'])
@jwt_required()
def get_command_center_summary():
    tenant_id = require_tenant_id()

    try:
        # Delegate financial calculations to the single source of truth, FinanceService.
        # This ensures both dashboards (/api/production/summary and /api/v1/dashboard/summary)
        # show the exact same financial metrics.
        financial_summary = FinanceService.get_daily_financial_summary(tenant_id)

        today_revenue = financial_summary['revenue_total_kes']
        feed_cost = financial_summary['feed_cost_total_kes']

        return jsonify({
            "today_revenue_kes": int(today_revenue),
            "today_feed_cost_kes": int(feed_cost),
            "today_total_costs_kes": int(financial_summary['total_costs_kes']),
            "net_margin_kes": int(financial_summary['net_margin_kes']),
        }), 200

    except Exception as e:
        current_app.logger.error(f"Dashboard aggregation failed for tenant {tenant_id}: {str(e)}")
        return error_response(ErrorCode.INTERNAL_ERROR, "An internal server error occurred while generating the dashboard.", status=500)


# Served at /api/production/summary by operations_alias (registered first) and at /api/dashboard below.
@jwt_required()
def get_production_summary():
    tenant_id = require_tenant_id()

    # Delegate financial calculations to the single source of truth.
    financial_summary = FinanceService.get_daily_financial_summary(tenant_id)
    revenue_total = financial_summary.get('revenue_total_kes', 0)
    feed_cost = financial_summary.get('feed_cost_total_kes', 0)
    total_costs = financial_summary.get('total_costs_kes', feed_cost)
    net_margin = financial_summary.get('net_margin_kes', 0)

    from app.models.finance import SalesLedger, Delivery

    today = farm_today()
    start_of_day, next_day = farm_day_bounds(today)

    milk_inventory = MilkInventoryRepository.summary_for_date(tenant_id=tenant_id, inventory_date=today)
    total_liters = milk_inventory['produced_liters']
    saleable_liters = milk_inventory['medically_saleable_liters']

    # Calculate total milk sold today from both buyer and customer sales channels
    total_sold_buyers = db.session.query(func.coalesce(func.sum(SalesLedger.liters_sold), 0)).filter(
        SalesLedger.tenant_id == tenant_id,
        SalesLedger.date == today,
    ).scalar() or 0

    total_sold_customers = db.session.query(func.coalesce(func.sum(Delivery.billable_liters), 0)).filter(
        Delivery.tenant_id == tenant_id,
        Delivery.date == today,
    ).scalar() or 0

    total_sold = float(total_sold_buyers) + float(total_sold_customers)
    remaining_milk = float(milk_inventory['remaining_liters'])

    cows_milked = db.session.query(func.count(func.distinct(MilkLog.cow_id))).filter(
        MilkLog.tenant_id == tenant_id,
        MilkLog.timestamp >= start_of_day,
        MilkLog.timestamp < next_day,
    ).scalar() or 0

    avg_per_cow = round(float(total_liters) / int(cows_milked), 1) if cows_milked else 0.0
    profit_per_liter = float(net_margin) / float(saleable_liters) if float(saleable_liters) > 0 else 0.0

    # Same figure as /api/production/summary: today's milk records flagged for review.
    alert_count = MilkRepository.status_counts_for_day(today, tenant_id=tenant_id).flagged

    return jsonify({
        'date': today.isoformat(),
        'production_total_liters': float(total_liters),
        'saleable_liters': float(saleable_liters),
        'total_sold_liters': total_sold,
        'calf_fed_liters': float(milk_inventory['disposition_liters']),
        'personal_consumption_liters': float(
            milk_inventory['customer_delivery_liters'] - Decimal(str(total_sold_customers))
        ),
        'remaining_milk_liters': remaining_milk,
        'revenue_total_kes': float(revenue_total),
        'feed_cost_total_kes': float(feed_cost),
        'total_costs_kes': float(total_costs),
        'net_margin_kes': float(net_margin),
        'operational_alerts': int(alert_count),
        'cows_milked': int(cows_milked),
        'avg_per_cow': avg_per_cow,
        'profit_per_liter': profit_per_liter,
        # Frontend-friendly aliases for dashboard cards.
        'total_liters': float(total_liters),
        'total_milk_today': float(total_liters),
        'cowsMilked': int(cows_milked),
        'avgPerCow': avg_per_cow,
        'profitPerLiter': profit_per_liter,
    }), 200


@dashboard_bp.route('/api/dashboard', methods=['GET'])
@jwt_required()
def get_dashboard_alias():
    """Provides a simple, intuitive alias for the main production summary dashboard."""
    # This endpoint serves as a friendly alias for the more specific /api/production/summary route.
    return get_production_summary()
