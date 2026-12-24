"""The archive rule: an animal leaves the herd and every count, its records stay, its tag is free again."""
from __future__ import annotations

import re
import time

from app.models.livestock import Cow

_SUFFIX = re.compile(r'_archived_\d+$')


class AnimalArchiveService:
    @staticmethod
    def archive(cow: Cow) -> None:
        """The caller commits. The suffix frees the tag: tags are unique among active animals only."""
        cow.is_active, cow.planned_dry_date = False, None
        cow.tag_number = f'{cow.tag_number}_archived_{int(time.time())}'

    @staticmethod
    def original_tag(cow: Cow) -> str:
        return _SUFFIX.sub('', cow.tag_number)
