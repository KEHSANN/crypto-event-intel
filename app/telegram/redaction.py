"""Secret scrubbing for anything that reaches a log line or an admin screen.

Kept separate from the repository so it stays importable (and testable) without
SQLAlchemy, and so there is exactly one implementation in the whole subsystem.
"""
from __future__ import annotations

import re

# key=value shapes first, then any long opaque token (API keys, bot tokens).
_SECRET = re.compile(r'(?i)(bot[_-]?token|api[_-]?key|secret|password|bearer|token)\s*[:=]\s*\S+')
_LONG_TOKEN = re.compile(r'\b[A-Za-z0-9_\-]{24,}\b')


def redact(text, limit=280) -> str:
    value = _SECRET.sub(r'\1=[redacted]', str(text or ''))
    value = _LONG_TOKEN.sub('[redacted]', value)
    return value[:limit]
