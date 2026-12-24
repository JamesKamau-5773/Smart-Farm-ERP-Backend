"""What a delivery request says, and what is wrong with it. Saves and locks nothing."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Optional

from app.services.delivery_confirmation import CONFIRM_OVER_AVAILABLE, CONFIRM_REPEAT, is_confirmed
from app.services.request_values import ValueRefused, parse_day, parse_id, parse_positive
from app.utils.api_errors import ApiError, ErrorCode


@dataclass(frozen=True)
class BatchRow:
    customer_id: int
    liters: Decimal
    confirm_repeat: bool


@dataclass
class BatchRequest:
    day: Optional[date] = None
    rows: list[BatchRow] = field(default_factory=list)
    confirm_over_available: bool = False
    customer_ids: set[int] = field(default_factory=set)  # of every readable row, the bad ones included
    problems: list[dict] = field(default_factory=list)
    fields: dict[str, str] = field(default_factory=dict)

    @classmethod
    def parse(cls, data) -> 'BatchRequest':
        data = data if isinstance(data, dict) else {}
        batch = cls(confirm_over_available=is_confirmed(data, CONFIRM_OVER_AVAILABLE))
        try:
            batch.day = parse_day(data.get('delivery_date'))
        except ValueRefused as error:
            batch.fields['delivery_date'] = error.reason
        rows = data.get('rows')
        if not rows:
            batch.fields['rows'] = 'required'
        elif not isinstance(rows, list):
            batch.fields['rows'] = 'invalid'
        else:
            batch._read(rows)
        return batch

    def _read(self, rows: list) -> None:
        listed = Counter()
        for raw in rows:
            if not isinstance(raw, dict):
                self.refuse(None, 'row', 'invalid')
                continue
            customer_id = self._checked(raw, 'customer_id', parse_id)
            liters = self._checked(raw, 'liters', parse_positive)
            if customer_id is None:
                continue
            self.customer_ids.add(customer_id)
            listed[customer_id] += 1
            if listed[customer_id] == 2:
                self.refuse(customer_id, 'customer_id', 'duplicate')
            if liters is not None:
                self.rows.append(BatchRow(customer_id, liters, is_confirmed(raw, CONFIRM_REPEAT)))

    def _checked(self, raw: dict, name: str, parse):
        try:
            return parse(raw.get(name))
        except ValueRefused as error:
            self.refuse(raw.get('customer_id'), name, error.reason)
            return None

    def refuse(self, customer_id, field_name: str, reason: str) -> None:
        self.problems.append({'customer_id': customer_id, 'field': field_name, 'reason': reason})

    def raise_if_refused(self) -> None:
        if self.problems or self.fields:
            raise ApiError(ErrorCode.VALIDATION_ERROR, 'Nothing was saved. Correct the deliveries listed and send them again.',
                           400, details={'rows': self.problems}, **({'fields': self.fields} if self.fields else {}))
