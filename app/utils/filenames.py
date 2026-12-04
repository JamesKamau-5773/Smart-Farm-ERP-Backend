"""Download file names people can keep: readable, and safe on every operating system."""
from __future__ import annotations

import re

# Reserved on Windows or macOS, or path separators; control characters too.
_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')
_SPACES = re.compile(r'\s+')


def safe_filename(name: str, max_length: int = 150) -> str:
    """``name`` with unsafe characters turned into spaces, spaces collapsed, no leading or trailing dots or spaces,
    at most ``max_length`` characters (the extension kept). Unicode (an en dash, a farm name in
    any script) stays; the response header encodes it."""
    stem, dot, extension = name.rpartition('.') if '.' in name else (name, '', '')
    stem = _SPACES.sub(' ', _UNSAFE.sub(' ', stem)).strip(' .')
    extension = _UNSAFE.sub('', extension)
    suffix = f'{dot}{extension}' if dot else ''
    return f'{stem[:max_length - len(suffix)].rstrip(" .")}{suffix}' or 'download'
