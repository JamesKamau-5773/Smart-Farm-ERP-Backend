from __future__ import annotations

import csv
import io
from datetime import timedelta
from uuid import uuid4

from flask import jsonify
from sqlalchemy.exc import IntegrityError

from app import db
from app.models.farm import Farm
from app.models.tenant import Tenant
from app.models.user import Role, User
from app.services.audit_service import record_audit
from app.services.auth_service import AuthService
from app.services.account_invitation_service import AccountInvitationService
from app.services.access_policy import require_assignable_role
from app.services.page_access import normalize_page_access
from app.utils.jwt_payload import cooperative_name, normalize_tenant_type, public_cooperative_id, public_farm_id, public_tenant_id
from app.utils.phone import phone_identifier, phone_username
from app.utils.auth_errors import WeakPasswordError
from app.utils.password_policy import PasswordPolicy
from app.utils.person_name import name_field, require_person_name
from app.utils.user_display import name_for_user
from app.utils.api_errors import ApiError, ErrorCode, error_response


class CooperativeService:
    INVITE_TOKEN_EXPIRY_DAYS = 7

    @staticmethod
    def _normalize_username(data: dict, phone_number: str, full_name: str) -> str:
        username = (data.get('username') or (phone_username(phone_number) if phone_number else '') or full_name or '').strip()
        if username:
            return username
        return f"member_{uuid4().hex[:12]}"

    @staticmethod
    def _default_farm_name(cooperative_name: str) -> str:
        return f"{cooperative_name} Main Farm"

    @staticmethod
    def _serialize_cooperative(tenant: Tenant) -> dict:
        return {
            'cooperative_id': public_cooperative_id(tenant.id, tenant.tenant_type),
            'tenant_id': public_tenant_id(tenant.id),
            'cooperative_name': cooperative_name(tenant.name, tenant.tenant_type),
            'tenant_name': tenant.name,
            'tenant_type': normalize_tenant_type(getattr(tenant, 'tenant_type', None)),
            'region': getattr(tenant, 'region', None),
            'registration_number': getattr(tenant, 'registration_number', None),
            'is_active': tenant.is_active,
        }

    @staticmethod
    def _csv_value(row: dict, *keys: str) -> str:
        for key in keys:
            value = row.get(key)
            if value is None:
                continue
            text_value = str(value).strip()
            if text_value:
                return text_value
        return ''

    @staticmethod
    def create_cooperative(data: dict, *, actor_id: int | None = None, ip_address: str | None = None):
        cooperative_name = (data.get('name') or data.get('cooperative_name') or '').strip()
        region = (data.get('region') or '').strip() or None
        registration_number = (data.get('registration_number') or data.get('registrationNumber') or '').strip() or None
        admin_name = (data.get('admin_name') or data.get('adminName') or '').strip()
        admin_phone = AuthService._normalize_phone_number(data.get('admin_phone_number') or data.get('adminPhoneNumber'))
        admin_username = (data.get('admin_username') or data.get('adminUsername') or (phone_username(admin_phone) if admin_phone else '')).strip()
        admin_password = data.get('admin_password') or data.get('adminPassword') or ''
        admin_email = (data.get('admin_email') or data.get('adminEmail') or '').strip() or None

        if not cooperative_name:
            return error_response(ErrorCode.VALIDATION_ERROR, 'name is required.', status=400)
        if not region:
            return error_response(ErrorCode.VALIDATION_ERROR, 'region is required.', status=400)
        if not registration_number:
            return error_response(ErrorCode.VALIDATION_ERROR, 'registration_number is required.', status=400)
        try:
            admin_name = require_person_name(admin_name, 'admin_name')
        except ApiError as error:
            return error.to_response()
        if not admin_username:
            return error_response(ErrorCode.VALIDATION_ERROR, 'admin_username or admin_phone_number is required.', status=400)
        violations = PasswordPolicy.violations(admin_password, personal_values=[admin_username, admin_phone, admin_email])
        if violations:
            return WeakPasswordError(violations).to_response()

        try:
            tenant = Tenant(
                name=cooperative_name,
                tenant_type='cooperative',
                region=region,
                registration_number=registration_number,
            )
            db.session.add(tenant)
            db.session.flush()

            farm = Farm(tenant_id=tenant.id, name=CooperativeService._default_farm_name(cooperative_name))
            db.session.add(farm)
            db.session.flush()

            admin_user = User(
                tenant_id=tenant.id,
                identifier=phone_identifier(admin_phone) if admin_phone else f"coop_admin_{tenant.id}",
                phone_number=admin_phone or None,
                username=admin_username,
                name=admin_name,
                email=admin_email,
                role=Role.ADMIN,
                is_active=True,
            )
            admin_user.set_password(admin_password)
            db.session.add(admin_user)
            db.session.flush()
            # The trial is granted when the admin (the owner) verifies their phone.
            record_audit(
                user_id=actor_id, action='COOPERATIVE_CREATED', entity_type='Tenant', entity_id=tenant.id,
                old_value=None,
                new_value={'name': tenant.name, 'region': tenant.region, 'admin_user_id': admin_user.id},
                ip_address=ip_address,
            )
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            return error_response(ErrorCode.CONFLICT, 'Could not create cooperative due to duplicate fields.', status=409)
        except Exception:
            db.session.rollback()
            return error_response(ErrorCode.INTERNAL_ERROR, 'Registration failed.', status=500)

        # No session for the new admin is issued here: the platform admin creating the
        # cooperative must not receive a token that acts as someone else. The cooperative
        # admin signs in with the credentials they were given.
        return jsonify({
            'message': 'Cooperative created successfully.',
            **CooperativeService._serialize_cooperative(tenant),
            'farm': {'id': public_farm_id(farm.id), 'name': farm.name},
            'admin': {
                'id': admin_user.id,
                'name': name_for_user(admin_user),
                'username': admin_user.username,
                'role': admin_user.role,
            },
        }), 201

    @staticmethod
    def invite_member(cooperative_id: str, data: dict, assignable_roles=None):
        try:
            cooperative_pk = int(str(cooperative_id).replace('tenant_', '').strip())
        except (TypeError, ValueError):
            return error_response(ErrorCode.VALIDATION_ERROR, 'Invalid cooperative id.', status=400)

        tenant = db.session.get(Tenant, cooperative_pk)
        if not tenant:
            return error_response(ErrorCode.NOT_FOUND, 'Tenant not found.', status=404)

        raw_name, name_key = name_field(data, 'full_name', 'name')
        phone_number = AuthService._normalize_phone_number(data.get('phone_number') or data.get('phoneNumber'))
        email = (data.get('email') or '').strip() or None
        try:
            role = require_assignable_role(data.get('role'), CooperativeService._allowed_roles(assignable_roles))
            page_access = normalize_page_access(data.get('page_access'), role)
            full_name = require_person_name(raw_name, name_key)
        except ApiError as error:
            return error.to_response()
        except ValueError as error:
            return error_response(ErrorCode.VALIDATION_ERROR, str(error), status=400)
        if not phone_number:
            return error_response(ErrorCode.VALIDATION_ERROR, 'phone_number is required and must be a valid phone number.', status=400)

        username = CooperativeService._normalize_username(data, phone_number, full_name)

        try:
            temp_password = uuid4().hex
            member = User(
                tenant_id=tenant.id,
                identifier=phone_identifier(phone_number),
                phone_number=phone_number,
                username=username,
                name=full_name,
                email=email,
                role=role,
                page_access=page_access,
                is_active=False,
                farm_location=(data.get('farm_location') or data.get('farmLocation') or data.get('location') or '').strip() or None,
            )
            member.set_password(temp_password)
            db.session.add(member)
            db.session.flush()  # For the invitation; the account and its invitation are saved together.

            invite_token = AccountInvitationService.create_short_invite_token(
                member,
                purpose=AccountInvitationService.LEGACY_MEMBER_INVITE_PURPOSE,
                expires_delta=timedelta(days=CooperativeService.INVITE_TOKEN_EXPIRY_DAYS),
            )
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            return error_response(ErrorCode.CONFLICT, 'Could not create member due to duplicate fields.', status=409)
        except Exception:
            db.session.rollback()
            return error_response(ErrorCode.INTERNAL_ERROR, 'Could not create member invite.', status=500)

        invite_url = AccountInvitationService._invite_url(invite_token)

        return jsonify({
            'message': 'Member invite created successfully.',
            'member': {
                'id': member.id,
                'name': name_for_user(member),
                'username': member.username,
                'role': member.role,
                'is_active': member.is_active,
                'farm_location': member.farm_location,
            },
            'invite_token': invite_token,
            'invite_url': invite_url,
            'cooperative_id': public_cooperative_id(tenant.id, tenant.tenant_type),
            'cooperative_name': cooperative_name(tenant.name, tenant.tenant_type),
        }), 201

    @staticmethod
    def _allowed_roles(assignable_roles):
        """The roles a request may assign: exactly ``assignable_roles``; None (platform admin
        routes only) means every tenant member role."""
        return set(Role.assignable_tenant_member_roles() if assignable_roles is None else assignable_roles)

    @staticmethod
    def _row_error(row_number: int, code: str, message: str, fields=None) -> dict:
        """One CSV row the import refused: ``{row, code, error, fields?}`` (codes as in errors.md)."""
        entry = {'row': row_number, 'code': code, 'error': message}
        if fields:
            entry['fields'] = fields
        return entry

    @staticmethod
    def import_members_from_csv(cooperative_id: str, file_storage, assignable_roles=None, *,
                                default_role=None, actor_id=None):
        """Members from a CSV. A row's role is its ``role`` column, else ``default_role``; there is
        no other default. Every role, given or default, must be one the inviter may assign: a bad
        ``default_role`` refuses the whole request, a bad or missing row role refuses that row."""
        try:
            cooperative_pk = int(str(cooperative_id).replace('tenant_', '').strip())
        except (TypeError, ValueError):
            return error_response(ErrorCode.VALIDATION_ERROR, 'Invalid cooperative id.', status=400)

        tenant = db.session.get(Tenant, cooperative_pk)
        if not tenant:
            return error_response(ErrorCode.NOT_FOUND, 'Tenant not found.', status=404)

        allowed_roles = CooperativeService._allowed_roles(assignable_roles)
        default_role = (default_role or '').strip() or None
        if default_role is not None:
            try:
                default_role = require_assignable_role(default_role, allowed_roles, 'default_role')
            except ApiError as error:
                return error.to_response()

        if not file_storage:
            return error_response(ErrorCode.VALIDATION_ERROR, 'CSV file is required.', status=400)

        raw_bytes = file_storage.read()
        if isinstance(raw_bytes, bytes):
            raw_text = raw_bytes.decode('utf-8-sig')
        else:
            raw_text = str(raw_bytes)

        csv_reader = csv.DictReader(io.StringIO(raw_text))
        if not csv_reader.fieldnames:
            return error_response(ErrorCode.VALIDATION_ERROR, 'CSV file must include a header row.', status=400)

        created_members = []
        errors = []
        row_error = CooperativeService._row_error

        for row_number, row in enumerate(csv_reader, start=2):
            if not any(str(value).strip() for value in row.values() if value is not None):
                continue

            full_name = CooperativeService._csv_value(row, 'full_name', 'name', 'member_name')
            phone_number = CooperativeService._csv_value(row, 'phone_number', 'phone', 'phoneNumber')
            email = CooperativeService._csv_value(row, 'email') or None
            farm_location = CooperativeService._csv_value(row, 'farm_location', 'farmLocation', 'location') or None
            row_role = CooperativeService._csv_value(row, 'role') or default_role
            normalized_phone = AuthService._normalize_phone_number(phone_number)
            username = CooperativeService._normalize_username(row, normalized_phone, full_name)

            if not full_name or not phone_number:
                missing = {key: 'required' for key, value in (('full_name', full_name), ('phone_number', phone_number))
                           if not value}
                errors.append(row_error(row_number, ErrorCode.VALIDATION_ERROR,
                                        'full_name and phone_number are required.', missing))
                continue
            try:
                full_name = require_person_name(full_name, 'full_name')
            except ApiError as error:
                errors.append(row_error(row_number, error.code, error.message, error.extra.get('fields')))
                continue
            if not normalized_phone:
                errors.append(row_error(row_number, ErrorCode.VALIDATION_ERROR, 'phone_number must be a valid phone number.',
                                        {'phone_number': 'invalid'}))
                continue
            try:
                role = require_assignable_role(row_role, allowed_roles)
            except ApiError as error:
                errors.append(row_error(row_number, error.code, error.message, error.extra.get('fields')))
                continue

            try:
                with db.session.begin_nested():
                    temp_password = uuid4().hex
                    member = User(
                        tenant_id=tenant.id,
                        identifier=phone_identifier(normalized_phone),
                        phone_number=normalized_phone,
                        username=username,
                        name=full_name,
                        email=email,
                        role=role,
                        page_access=normalize_page_access(None, role),
                        is_active=False,
                        farm_location=farm_location,
                    )
                    member.set_password(temp_password)
                    db.session.add(member)
                    db.session.flush()

                    invite_token = AccountInvitationService.create_short_invite_token(
                        member,
                        purpose=AccountInvitationService.LEGACY_MEMBER_INVITE_PURPOSE,
                        expires_delta=timedelta(days=CooperativeService.INVITE_TOKEN_EXPIRY_DAYS),
                    )

                    invite_url = AccountInvitationService._invite_url(invite_token)

                    created_members.append({
                        'id': member.id,
                        'name': name_for_user(member),
                        'username': member.username,
                        'phone_number': normalized_phone,
                        'farm_location': farm_location,
                        'role': member.role,
                        'is_active': member.is_active,
                        'invite_token': invite_token,
                        'invite_url': invite_url,
                    })
            except IntegrityError:
                errors.append(row_error(row_number, ErrorCode.CONFLICT, 'Could not create member due to duplicate fields.'))
            except Exception:
                errors.append(row_error(row_number, ErrorCode.INTERNAL_ERROR, 'Could not create member from CSV row.'))

        try:
            if created_members:
                # Which members a CSV import created, and by whom: ids only, no personal data.
                record_audit(
                    user_id=actor_id, action='MEMBERS_IMPORTED', entity_type='Tenant', entity_id=tenant.id,
                    old_value=None, new_value={'member_ids': [member['id'] for member in created_members]},
                    ip_address=None,
                )
            db.session.commit()
        except Exception:
            db.session.rollback()
            return error_response(ErrorCode.INTERNAL_ERROR, 'Could not import members.', status=500)

        status_code = 201 if not errors else 207
        return jsonify({
            'message': 'CSV member import completed.',
            'cooperative_id': public_cooperative_id(tenant.id, tenant.tenant_type),
            'cooperative_name': cooperative_name(tenant.name, tenant.tenant_type),
            'created_count': len(created_members),
            'error_count': len(errors),
            'members': created_members,
            'errors': errors,
        }), status_code

    @staticmethod
    def claim_member_invite(token: str, password: str):
        return AccountInvitationService.claim_invite(token, password)
