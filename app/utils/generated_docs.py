"""Shared pieces of the contract docs generated from code (docs/contracts/*.md)."""
from __future__ import annotations

import pathlib
from typing import Iterable, List, Sequence

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent


def markdown_table(headers: Sequence[str], rows: Iterable[Sequence[str]]) -> List[str]:
    lines = ['| ' + ' | '.join(headers) + ' |', '|' + '---|' * len(headers)]
    lines += ['| ' + ' | '.join(str(cell).replace('|', '\\|') for cell in row) + ' |' for row in rows]
    return lines


def write(relative_path: str, text: str) -> pathlib.Path:
    path = REPO_ROOT / relative_path
    path.write_text(text)
    return path
