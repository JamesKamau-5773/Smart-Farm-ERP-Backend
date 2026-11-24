from __future__ import annotations

from flask import jsonify
from sqlalchemy.exc import IntegrityError

from app import db
from app.models.hr import EmployeeOnboardingStatus
from app.repositories.hr_repo import EmployeeRepository
from app.services.audit_service import record_audit
from app.services.staff_account_service import StaffAccountService
from app.services.page_access import normalize_page_access
from app.utils.auth_errors import WeakPasswordError
from app.utils.password_policy import PasswordPolicy
from app.utils.api_errors import ErrorCode, error_response


class AccountProvisioningService:
    @staticmethod
    def provision_employee(tenant_id: int, employee_id: int, data: dict, *, actor_id: int, ip_address=None):
        employee = EmployeeRepository.get_by_id_for_tenant(employee_id, tenant_id)
        if not employee:
            return error_response(ErrorCode.NOT_FOUND, 'Employee not found for this tenant.', status=404)

        password = data.get('password') or ''
        violations = PasswordPolicy.violations(password)
        if violations:
            return WeakPasswordError(violations).to_response()
        try:
            role = StaffAccountService.validate_role(data.get('role'))
        except ValueError as error:
            return error_response(ErrorCode.VALIDATION_ERROR, str(error), status=400)

        if employee.user and employee.user.is_active:
            return error_response(ErrorCode.CONFLICT, 'Employee already has an active linked account.', status=409)

        try:
            page_access = normalize_page_access(data.get('page_access'), role)
        except ValueError as error:
            return error_response(ErrorCode.VALIDATION_ERROR, str(error), status=400)

        try:
            account = employee.user
            if account:
                account.role = role
                account.page_access = page_access
                account.set_password(password)
                account.is_active = True
                account.requires_password_reset = True
            else:
                account = StaffAccountService.create_linked_account(
                    employee,
                    data,
                    role=role,
                    password=password,
                    is_active=True,
                    requires_password_reset=True,
                )
                account.page_access = page_access

            employee.onboarding_status = EmployeeOnboardingStatus.PASSWORD_RESET_REQUIRED
            employee.onboarding_invite_nonce = None
            employee.onboarding_invite_expires_at = None
            record_audit(
                user_id=actor_id,
                action='PROVISION_STAFF_ACCOUNT',
                entity_type='Employee',
                entity_id=employee.id,
                old_value=None,
                new_value={'role': role, 'status': EmployeeOnboardingStatus.PASSWORD_RESET_REQUIRED},
                ip_address=ip_address,
            )
            db.session.commit()
        except LookupError as error:
            db.session.rollback()
            return error_response(ErrorCode.CONFLICT, str(error), status=409)
        except IntegrityError:
            db.session.rollback()
            return error_response(ErrorCode.CONFLICT, 'Could not provision account due to duplicate account details.', status=409)
        except Exception:
            db.session.rollback()
            return error_response(ErrorCode.INTERNAL_ERROR, 'Could not provision employee account.', status=500)

        return jsonify({
            'message': 'Employee account provisioned successfully.',
            'employee_id': employee.id,
            'onboarding_status': employee.onboarding_status,
            'account': {
                'id': account.id,
                'username': account.username,
                'role': account.role,
                'is_active': account.is_active,
                'requires_password_reset': account.requires_password_reset,
            },
        }), 201
