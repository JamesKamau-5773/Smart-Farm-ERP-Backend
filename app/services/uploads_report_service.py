"""Read-only report: where stored file references point (``flask uploads report``).

Counts, per table and column, how many references are local ``/uploads/...`` paths (or local
private keys) and how many are on Cloudinary. Local files on Render are lost on every deploy,
so local references in production are files that no longer exist. Nothing is changed.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List

from sqlalchemy import func, select

from app import db
from app.models.finance import TransactionAttachment
from app.models.hr import Employee
from app.models.livestock import BreedingLog, Cow
from app.services.media_storage import CLOUDINARY_KEY_PREFIX

LOCAL_PREFIX = '/uploads/'
CLOUDINARY_HOST_PREFIX = 'https://res.cloudinary.com/'


@dataclass(frozen=True)
class ReferenceCount:
    source: str
    local: int
    cloudinary: int
    other: int


@dataclass(frozen=True)
class _Column:
    label: str
    column: object
    private: bool  # Private keys: "cloudinary:..." on Cloudinary, a relative path when local.


_COLUMNS = (
    _Column('cows.photo_url', Cow.photo_url, False),
    _Column('breeding_logs.certificate_image_url', BreedingLog.certificate_image_url, False),
    _Column('employees.id_card_doc_url', Employee.id_card_doc_url, False),
    _Column('employees.contract_doc_url', Employee.contract_doc_url, False),
    _Column('transaction_attachments.stored_path', TransactionAttachment.stored_path, True),
)


def _count(column, condition) -> int:
    return db.session.execute(select(func.count()).where(column.isnot(None), condition)).scalar() or 0


class UploadsReportService:
    @staticmethod
    def report() -> List[ReferenceCount]:
        rows = []
        for spec in _COLUMNS:
            column = spec.column
            if spec.private:
                cloudinary = _count(column, column.startswith(CLOUDINARY_KEY_PREFIX))
                local = _count(column, ~column.startswith(CLOUDINARY_KEY_PREFIX))
                other = 0
            else:
                local = _count(column, column.startswith(LOCAL_PREFIX))
                cloudinary = _count(column, column.startswith(CLOUDINARY_HOST_PREFIX))
                other = _count(column, ~column.startswith(LOCAL_PREFIX) & ~column.startswith(CLOUDINARY_HOST_PREFIX))
            rows.append(ReferenceCount(spec.label, local, cloudinary, other))
        return rows
