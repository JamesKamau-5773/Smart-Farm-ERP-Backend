from __future__ import annotations
import hmac

from flask import jsonify, current_app
from flask_jwt_extended import create_access_token, decode_token, get_jwt, set_access_cookies, unset_jwt_cookies, verify_jwt_in_request
from sqlalchemy.exc import IntegrityError
from uuid import uuid4

from app import db
from app.models.farm import Farm
from app.models.tenant import Tenant
from app.models.user import RevokedToken, Role, User
from datetime import datetime, timedelta, timezone
from app import bcrypt
from app.repositories.user_repo import UserRepository
from app.services.account_state_service import AccountStateService
from app.services.login_identifier_resolver import LoginIdentifierResolver
from app.services.session_service import AuthMethod, SessionService
from app.services.signup_source import SignupSource
from app.services.workspace_provisioning_service import WorkspaceProvisioningService, WorkspaceRequest
from app.utils.auth_errors import AuthError
from app.utils.password_policy import PasswordPolicy
from app.utils.person_name import name_field, require_person_name
from app.utils.user_display import name_for_user
from app.services.session_payload import session_fields
from app.utils.phone import InvalidPhoneNumber, phone_identifier, phone_username, to_e164, try_to_e164
from app.utils.jwt_payload import (
    build_auth_payload,
    normalize_tenant_type,
    parse_public_int_id,
)
from app.services.page_access import stored_page_access
from app.services.platform_account_service import NewSuperAdmin, PlatformAccountService, SuperAdminExists
from app.services.platform_tenant import PlatformTenant
from app.utils.api_errors import INTERNAL_ERROR_MESSAGE, ErrorCode, error_response


def _normalize_email(value):
    email = (value or '').strip().lower()
    if not email:
        return None
    local, _, domain = email.partition('@')
    if not local or '.' not in domain or len(email) > 120:
        raise AuthError('VALIDATION_ERROR', 'email must be a valid email address.', fields={'email': 'invalid'})
    return email


class AuthService:
    _dummy_password_hash = None

    @staticmethod
    def _equalize_failed_login_timing(password):
        # Run one bcrypt comparison for unknown identifiers so response time does
        # not reveal whether an account exists.
        if AuthService._dummy_password_hash is None:
            AuthService._dummy_password_hash = bcrypt.generate_password_hash('timing-equalizer').decode('utf-8')
        bcrypt.check_password_hash(AuthService._dummy_password_hash, password or '')

    @staticmethod
    def bootstrap_available():
        """Whether POST /api/auth/register may create the super admin.

        All three must hold: ALLOW_SUPER_ADMIN_BOOTSTRAP is on (off by default, so the
        path is closed unless an operator opens it), a BOOTSTRAP_SUPER_ADMIN_KEY is set,
        and no super admin exists. The partial unique index is the final guard.
        """
        if not current_app.config.get('ALLOW_SUPER_ADMIN_BOOTSTRAP'):
            return False
        if not (current_app.config.get('BOOTSTRAP_SUPER_ADMIN_KEY') or '').strip():
            return False
        return PlatformAccountService.super_admin() is None

    @staticmethod
    def _bootstrap_key_matches(supplied: str) -> bool:
        expected = (current_app.config.get('BOOTSTRAP_SUPER_ADMIN_KEY') or '').strip()
        supplied = (supplied or '').strip()
        # Constant time, so response timing reveals nothing about the key.
        return bool(expected and supplied) and hmac.compare_digest(supplied.encode('utf-8'), expected.encode('utf-8'))

    @staticmethod
    def _normalize_phone_number(value):
        """E.164 for a valid number, '' otherwise."""
        return try_to_e164(value) or ''

    @staticmethod
    def _resolve_phone_number(user):
        if getattr(user, 'phone_number', None):
            return user.phone_number
        # Rows created before phone_number was populated.
        identifier = (getattr(user, 'identifier', None) or '').strip()
        if identifier.startswith('phone_'):
            return try_to_e164(identifier[len('phone_'):])
        return None

    @staticmethod
    def _find_user_by_phone(phone_number: str):
        return LoginIdentifierResolver.resolve_phone(phone_number or '')

    @staticmethod
    def _ensure_default_tenant_and_farm(user):
        """Best-effort safety net for older DBs / seedless dev envs."""
        tenant = getattr(user, "tenant", None)
        if tenant is None and getattr(user, "tenant_id", None) is not None:
            tenant = db.session.get(Tenant, user.tenant_id)

        if tenant is None:
            tenant = Tenant(name="Default Tenant", tenant_type="single")
            db.session.add(tenant)
            db.session.flush()
            user.tenant_id = tenant.id
            user.tenant = tenant

        if PlatformTenant.is_platform(tenant):
            # The platform workspace never gets a farm: its sessions carry no farm.
            return tenant, []

        farms = list(getattr(tenant, "farms", []) or [])
        if not farms:
            farm = Farm(tenant_id=tenant.id, name="Default Farm")
            db.session.add(farm)
            db.session.flush()
            farms = [farm]

        db.session.commit()
        return tenant, farms

    @staticmethod
    def _pick_active_farm(*, tenant, farms, requested_farm_id: str | None):
        if not farms:
            return None  # Platform sessions only.

        tenant_type = normalize_tenant_type(getattr(tenant, "tenant_type", None))

        if tenant_type == "single":
            return farms[0]

        # cooperative
        if requested_farm_id:
            requested_pk = parse_public_int_id(requested_farm_id, "farm_")
            for farm in farms:
                if farm.id == requested_pk:
                    return farm
            raise ValueError("Invalid farm_id for this tenant")

        return farms[0]

    @staticmethod
    def _session_lifetime(user, requested=None):
        """Token lifetime. The super admin's tokens are short until 2FA passes (MfaService issues
        the longer verified session itself); None means JWT_ACCESS_TOKEN_EXPIRES."""
        if requested is not None:
            return requested
        if getattr(user, 'role', None) == Role.SUPER_ADMIN:
            return timedelta(minutes=int(current_app.config.get('PLATFORM_ADMIN_PENDING_MFA_MINUTES') or 10))
        return None

    @staticmethod
    def _issue_token_and_payload(*, user, tenant, farms, active_farm, auth_method=AuthMethod.PASSWORD,
                                 expires_delta=None, on_issued=None):
        """Builds the access token. ``on_issued(jti, expires_at)`` runs once the token exists,
        before the live account state is read into the payload (MFA records its session there)."""
        expires_delta = AuthService._session_lifetime(user, expires_delta)
        tenant_type = normalize_tenant_type(getattr(tenant, "tenant_type", None))
        available_farms = [(f.id, f.name) for f in farms]
        phone_number = AuthService._resolve_phone_number(user)

        payload = build_auth_payload(
            user_id=user.id,
            name=name_for_user(user),
            username=user.username,
            phone_number=phone_number,
            role=user.role,
            requires_password_reset=bool(user.requires_password_reset),
            farm_location=getattr(user, 'farm_location', None),
            tenant_pk=tenant.id,
            tenant_name=tenant.name,
            tenant_type=tenant_type,
            active_farm_pk=active_farm.id if active_farm else None,
            active_farm_name=active_farm.name if active_farm else None,
            available_farms=available_farms,
            page_access=stored_page_access(user),
        )

        additional_claims = dict(payload)
        additional_claims.pop("sub", None)
        additional_claims.update(SessionService.session_claims(user, auth_method))

        # expires_delta=None means the configured JWT_ACCESS_TOKEN_EXPIRES.
        access_token = create_access_token(
            identity=str(user.id),
            additional_claims=additional_claims,
            expires_delta=expires_delta,
        )
        issued = decode_token(access_token)
        if on_issued is not None:
            on_issued(issued['jti'], datetime.fromtimestamp(issued['exp'], tz=timezone.utc))

        # The answer's body is the session fields, read live (the same as GET /api/auth/me);
        # `sub` stays for older clients.
        body = {'sub': payload['sub'], **session_fields(
            user, tenant=tenant, active_farm=active_farm, farms=farms, auth_method=auth_method,
            jti=issued['jti'], expires_at=datetime.fromtimestamp(issued['exp'], tz=timezone.utc),
        )}
        return access_token, body

    @staticmethod
    def start_session(user, *, farm_id=None, auth_method=AuthMethod.PASSWORD, expires_delta=None, on_issued=None):
        """Issue a session for an already-authenticated user: the access token in
        the JSON body and in the httpOnly cookie. Every sign-in route ends here."""
        if not user.is_active:
            return error_response(ErrorCode.ACCOUNT_DISABLED, "Account is disabled. Contact Farm Administrator.", status=403)

        tenant, farms = AuthService._ensure_default_tenant_and_farm(user)
        try:
            active_farm = AuthService._pick_active_farm(tenant=tenant, farms=farms, requested_farm_id=farm_id)
        except ValueError as e:
            return error_response(ErrorCode.INVALID_FARM, str(e), status=400)

        expires_delta = AuthService._session_lifetime(user, expires_delta)
        try:
            access_token, payload = AuthService._issue_token_and_payload(
                user=user,
                tenant=tenant,
                farms=farms,
                active_farm=active_farm,
                auth_method=auth_method,
                expires_delta=expires_delta,
                on_issued=on_issued,
            )
        except ValueError:
            current_app.logger.exception('Could not build the session for user %s.', user.id)
            return error_response(ErrorCode.INTERNAL_ERROR, INTERNAL_ERROR_MESSAGE, status=500)

        response = jsonify({
            "access_token": access_token,
            **payload,
        })

        # A shortened session also gets a cookie that expires with it.
        set_access_cookies(response, access_token, max_age=int(expires_delta.total_seconds()) if expires_delta else None)
        return response, 200

    @staticmethod
    def authenticate_user(identifier, password, farm_id=None):
        candidates = LoginIdentifierResolver.candidates(identifier)
        if not candidates:
            AuthService._equalize_failed_login_timing(password)
        user = next((candidate for candidate in candidates if candidate.check_password(password)), None)

        if user:
            return AuthService.start_session(user, farm_id=farm_id)

        return error_response(ErrorCode.INVALID_CREDENTIALS, "Invalid username or password", status=401)

    @staticmethod
    def update_profile(user, data, *, ip_address=None):
        """Apply profile edits to a user. Phone and email changes are normalised,
        checked for uniqueness and reset the matching verified flag.
        """
        from app.services.email_verification_service import EmailVerificationService

        data = data or {}
        email_changed = False
        too_long = {
            field: 'too_long'
            for field, limit in (('name', 120), ('farm_location', 150))
            if len((data.get(field) or '').strip() if isinstance(data.get(field), str) else '') > limit
        }
        if too_long:
            return error_response(ErrorCode.VALIDATION_ERROR, "name is limited to 120 characters and farm_location to 150.", status=400, extra={'fields': too_long})
        # Setting a name: a real one (BR-033). This is how an account with name_required sets it.
        new_name = require_person_name(data.get('name'), 'name') if 'name' in data else None
        try:
            if new_name is not None:
                user.name = new_name
            if 'farm_location' in data:
                user.farm_location = (data.get('farm_location') or '').strip() or None

            if 'phone_number' in data:
                raw = (data.get('phone_number') or '').strip()
                normalized = to_e164(raw) if raw else None
                if normalized != user.phone_number:
                    if normalized and UserRepository.get_by_phone(normalized):
                        return error_response(ErrorCode.PHONE_IN_USE, "phone_number is already in use by another account", status=409)
                    # Empty/null clears the number (disconnects the WhatsApp bot).
                    user.phone_number = normalized
                    user.phone_verified = False

            if 'email' in data:
                normalized_email = _normalize_email(data.get('email'))
                if normalized_email != user.email:
                    conflict = UserRepository.get_by_email_ci(normalized_email) if normalized_email else None
                    if conflict and conflict.id != user.id:
                        return error_response(ErrorCode.EMAIL_IN_USE, "email is already in use by another account", status=409)
                    user.email = normalized_email
                    user.email_verified = False
                    email_changed = bool(normalized_email)

            db.session.commit()
        except InvalidPhoneNumber:
            db.session.rollback()
            return error_response(ErrorCode.INVALID_PHONE, "phone_number must be a valid phone number.", status=400)
        except AuthError as error:
            db.session.rollback()
            return error.to_response()
        except IntegrityError:
            db.session.rollback()
            return error_response(ErrorCode.DUPLICATE_FIELD, "phone_number or email is already in use by another account", status=409)
        except Exception:
            db.session.rollback()
            return error_response(ErrorCode.INTERNAL_ERROR, "Failed to update profile", status=500)

        if email_changed:
            EmailVerificationService.send_if_possible(user, ip_address=ip_address)

        return jsonify({
            "message": "Profile updated",
            "id": user.id,
            "name": name_for_user(user),
            "farm_location": getattr(user, 'farm_location', None),
            "phone_number": user.phone_number,
            "email": user.email,
            "account_flags": AccountStateService.account_flags(user),
        }), 200

    @staticmethod
    def register_workspace(data, *, ip_address=None):
        from app.services.email_verification_service import EmailVerificationService

        data = data or {}
        farm_name = (data.get('farm_name') or '').strip()
        raw_phone = (data.get('phone_number') or '').strip()
        password = data.get('password') or ''
        requested_role = (data.get('role') or '').strip().upper()
        bootstrap_key = (data.get('bootstrap_key') or data.get('bootstrapKey') or '').strip()

        if not farm_name and requested_role != 'SUPER_ADMIN':
            return error_response(ErrorCode.VALIDATION_ERROR, "farm_name is required", status=400)
        if not raw_phone:
            return error_response(ErrorCode.VALIDATION_ERROR, "phone_number is required", status=400)
        try:
            phone_number = to_e164(raw_phone)
        except InvalidPhoneNumber:
            return error_response(ErrorCode.INVALID_PHONE, "phone_number must be a valid phone number.", status=400)
        try:
            email = _normalize_email(data.get('email'))
        except AuthError as error:
            return error.to_response()
        username = (data.get('username') or '').strip() or phone_username(phone_number)

        if requested_role == 'SUPER_ADMIN':
            if not AuthService.bootstrap_available():
                return error_response(ErrorCode.BOOTSTRAP_UNAVAILABLE, "SUPER_ADMIN bootstrap is unavailable.", status=403)
            if not AuthService._bootstrap_key_matches(bootstrap_key):
                return error_response(ErrorCode.INVALID_BOOTSTRAP_KEY, "Invalid bootstrap key for SUPER_ADMIN registration.", status=403)
            return AuthService._bootstrap_super_admin(data, phone_number, email, username, password)
        role = 'FARMER'

        existing_user = AuthService._find_user_by_phone(phone_number) or UserRepository.get_by_username(username)
        if existing_user:
            if existing_user.check_password(password):
                tenant = getattr(existing_user, 'tenant', None) or db.session.get(Tenant, existing_user.tenant_id)
                if tenant is None:
                    return error_response(ErrorCode.INTERNAL_ERROR, "Registration failed", status=500)
                farms = list(getattr(tenant, 'farms', []) or [])
                if not farms:
                    farm = Farm(tenant_id=tenant.id, name=farm_name)
                    db.session.add(farm)
                    db.session.flush()
                    farms = [farm]
                active_farm = farms[0]
                access_token, payload = AuthService._issue_token_and_payload(
                    user=existing_user,
                    tenant=tenant,
                    farms=farms,
                    active_farm=active_farm,
                )
                response = jsonify({
                    "message": "Workspace already exists",
                    "phone_number": AuthService._resolve_phone_number(existing_user),
                    "access_token": access_token,
                    **payload,
                })
                set_access_cookies(response, access_token)
                return response, 200
            return error_response(ErrorCode.PHONE_IN_USE, "phone_number is already in use", status=409)

        # A new account needs a real name: never the phone number (BR-033).
        display_name = require_person_name(*name_field(data, 'full_name', 'name'))
        if email and UserRepository.get_by_email_ci(email):
            return error_response(ErrorCode.EMAIL_IN_USE, "email is already in use", status=409)
        try:
            PasswordPolicy.enforce(password, personal_values=[username, phone_number, (email or '').split('@')[0]])
        except AuthError as error:
            return error.to_response()

        tenant_name = (data.get('tenant_name') or '').strip() or f"{farm_name} Tenant"

        try:
            tenant_type = normalize_tenant_type(data.get('tenant_type'))
        except ValueError as e:
            return error_response(ErrorCode.VALIDATION_ERROR, str(e), status=400)

        try:
            user, tenant, farm = WorkspaceProvisioningService.create(WorkspaceRequest(
                farm_name=farm_name,
                tenant_name=tenant_name,
                tenant_type=tenant_type,
                role=role,
                display_name=display_name,
                username=username,
                identifier=data.get('identifier') or phone_identifier(phone_number),
                phone_number=phone_number,
                email=email,
                password=password,
                signup_source=SignupSource.from_payload(data.get('signup_source')),
            ))
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            return error_response(ErrorCode.DUPLICATE_ACCOUNT, "Could not complete registration due to duplicate fields", status=409)
        except Exception:
            db.session.rollback()
            return error_response(ErrorCode.INTERNAL_ERROR, "Registration failed", status=500)

        if email:
            EmailVerificationService.send_if_possible(user, ip_address=ip_address)

        access_token, payload = AuthService._issue_token_and_payload(
            user=user,
            tenant=tenant,
            farms=[farm],
            active_farm=farm,
        )

        response = jsonify({
            "message": "Workspace registered successfully",
            "access_token": access_token,
            **payload,
        })
        set_access_cookies(response, access_token)
        return response, 201

    @staticmethod
    def _bootstrap_super_admin(data, phone_number, email, username, password):
        """Creates the one super admin, in the platform tenant. Only reached with a valid bootstrap key."""
        if AuthService._find_user_by_phone(phone_number) or UserRepository.get_by_username(username):
            return error_response(ErrorCode.PHONE_IN_USE, "phone_number or username is already in use", status=409)
        name = require_person_name(*name_field(data, 'full_name', 'name'))
        if email and UserRepository.get_by_email_ci(email):
            return error_response(ErrorCode.EMAIL_IN_USE, "email is already in use", status=409)
        try:
            PasswordPolicy.enforce(password, personal_values=[username, phone_number, (email or '').split('@')[0]])
        except AuthError as error:
            return error.to_response()

        try:
            user = PlatformAccountService.create_super_admin(NewSuperAdmin(
                username=username,
                identifier=data.get('identifier') or phone_identifier(phone_number),
                name=name,
                password=password,
                phone_number=phone_number,
                email=email,
            ))
            db.session.commit()
        except SuperAdminExists:
            db.session.rollback()
            return error_response(ErrorCode.BOOTSTRAP_UNAVAILABLE, "SUPER_ADMIN bootstrap is unavailable.", status=403)
        except IntegrityError:
            db.session.rollback()
            return error_response(ErrorCode.DUPLICATE_ACCOUNT, "Could not complete registration due to duplicate fields", status=409)

        tenant = user.tenant
        access_token, payload = AuthService._issue_token_and_payload(
            user=user, tenant=tenant, farms=[], active_farm=None,
        )
        response = jsonify({
            "message": "Super admin registered successfully",
            "access_token": access_token,
            **payload,
        })
        set_access_cookies(response, access_token)
        return response, 201

    @staticmethod
    def switch_farm(user_id: str, farm_id: str, auth_method: str = AuthMethod.PASSWORD):
        user = UserRepository.get_by_id(int(user_id))
        if not user:
            return error_response(ErrorCode.NOT_FOUND, "User not found", status=404)

        tenant, farms = AuthService._ensure_default_tenant_and_farm(user)
        tenant_type = normalize_tenant_type(getattr(tenant, "tenant_type", None))
        if tenant_type != "cooperative":
            return error_response(ErrorCode.FORBIDDEN, "Farm switching is only allowed for cooperative tenants", status=403)

        try:
            active_farm = AuthService._pick_active_farm(tenant=tenant, farms=farms, requested_farm_id=farm_id)
        except ValueError as e:
            return error_response(ErrorCode.VALIDATION_ERROR, str(e), status=400)

        access_token, payload = AuthService._issue_token_and_payload(
            user=user,
            tenant=tenant,
            farms=farms,
            active_farm=active_farm,
            auth_method=auth_method,
        )

        response = jsonify({
            "access_token": access_token,
            **payload,
        })
        set_access_cookies(response, access_token)
        return response, 200

    @staticmethod
    def logout_user():
        verify_jwt_in_request(optional=True)
        claims = get_jwt() or {}
        token_id = claims.get('jti')
        expires_at = claims.get('exp')
        if token_id and expires_at:
            existing = RevokedToken.query.filter_by(jti=token_id).first()
            if not existing:
                db.session.add(RevokedToken(
                    jti=token_id,
                    expires_at=datetime.fromtimestamp(expires_at, tz=timezone.utc),
                ))
                db.session.commit()
        response = jsonify({"message": "Successfully logged out."})
        unset_jwt_cookies(response)
        return response, 200
