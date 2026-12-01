"""Serves locally stored uploads (animal photos, AI certificates) to signed-in users of the owning tenant.

The access rule lives in app/services/upload_access_service.py. Browsers send the
session cookie with <img> requests to the API on the same site, so images keep working.
A missing file and another farm's file answer the same 404 FILE_NOT_AVAILABLE, so the
frontend can show a "file no longer available" placeholder and nothing can be probed.
"""

from __future__ import annotations

from flask import Blueprint, current_app, send_from_directory
from flask_jwt_extended import jwt_required
from werkzeug.exceptions import NotFound

from app.services.upload_access_service import UploadAccessService
from app.utils.api_errors import ApiError, ErrorCode
from app.utils.current_user import require_current_user

uploads_bp = Blueprint('uploads', __name__)

# The text every 404 has always had; the code tells the frontend to show a placeholder.
_NOT_AVAILABLE = 'Resource not found.'


@uploads_bp.route('/uploads/<path:filename>', methods=['GET'])
@jwt_required()
def serve_upload(filename):
    path = UploadAccessService.allowed_path(require_current_user(), filename)
    if path is None:
        raise ApiError(ErrorCode.FILE_NOT_AVAILABLE, _NOT_AVAILABLE, 404)
    try:
        response = send_from_directory(current_app.config['UPLOAD_ROOT'], path)
    except NotFound:
        raise ApiError(ErrorCode.FILE_NOT_AVAILABLE, _NOT_AVAILABLE, 404)
    # Per-user content: never stored by shared caches.
    response.headers['Cache-Control'] = 'private, max-age=300'
    return response
