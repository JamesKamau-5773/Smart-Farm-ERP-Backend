from __future__ import annotations

import io

from flask import Blueprint, g, render_template, send_file
from flask_jwt_extended import jwt_required
from weasyprint import HTML

from app.models.user import Role
from app.services.export_service import AnimalPassportService
from app.utils.decorators import require_tenant_context, role_required
from app.utils import get_tenant_id_from_context
from app.utils.brand_assets import logo_data_uri
from app.utils.api_errors import ErrorCode, error_response

export_bp = Blueprint('export', __name__)


@export_bp.route('/api/v1/export/animal/<int:animal_id>/pdf', methods=['GET'])
@jwt_required()
@require_tenant_context
@role_required(Role.FARMER, Role.VET)
def export_animal_passport(animal_id):
    tenant_id = get_tenant_id_from_context()
    if tenant_id is None:
        return error_response(ErrorCode.VALIDATION_ERROR, "Missing or invalid tenant context.", status=400)

    passport_context = AnimalPassportService.build_passport_context(animal_id=animal_id, tenant_id=tenant_id)
    if passport_context is None:
        return error_response(ErrorCode.NOT_FOUND, "Animal not found.", status=404)

    html_string = render_template('pdf/animal_passport.html', logo_src=logo_data_uri(), **passport_context)
    pdf_bytes = HTML(string=html_string).write_pdf()

    animal = passport_context['animal']
    filename = f"Maziwa_Smart_Passport_{animal['tag_number']}.pdf"

    return send_file(
        io.BytesIO(pdf_bytes),
        mimetype='application/pdf',
        as_attachment=True,
        download_name=filename,
    )