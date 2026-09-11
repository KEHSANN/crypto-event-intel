"""In-Telegram log tail.

A bounded logging handler buffers records in memory and a flusher persists them
into `bot_logs`. Design constraints:

  * `emit()` never touches the database (no re-entrancy through SQLAlchemy logs),
  * the buffer is bounded, so a log storm can never exhaust memory,
  * every message is redacted before it is stored,
  * failure to log is never allowed to break the bot.
"""
import logging
from collections import deque
from datetime import datetime
from threading import Lock

from .security import redact

CATEGORY_BY_PREFIX = (
    ('app.providers', 'ai'),
    ('app.pipeline', 'ai'),
    ('app.telegram', 'telegram'),
    ('telegram', 'telegram'),
    ('app.sources', 'sources'),
    ('app.db', 'db'),
    ('app.feedback', 'feedback'),
    ('httpx', 'sources'),
)
LEVEL_GROUPS = {
    'errors': ('ERROR', 'CRITICAL'),
    'warn': ('WARNING',),
    'info': ('INFO',),
}


def category_for(logger_name):
    name = str(logger_name or '')
    for prefix, category in CATEGORY_BY_PREFIX:
        if name.startswith(prefix):
            return category
    return 'system'


class BotLogHandler(logging.Handler):
    """Ring buffer of recent log records, drained by `flush_to_repo`."""

    def __init__(self, capacity=500, secrets=(), min_level=logging.INFO):
        super().__init__(level=min_level)
        self._buffer = deque(maxlen=max(50, int(capacity)))
        self._lock = Lock()
        self._secrets = tuple(secrets or ())

    def emit(self, record):
        try:
            if str(record.name or '').startswith(('sqlalchemy', 'app.telegram.logbus')):
                return
            message = redact(record.getMessage(), self._secrets)[:1000]
            row = {'created_at': datetime.utcfromtimestamp(record.created),
                   'level': record.levelname[:12],
                   'category': category_for(record.name),
                   'logger': str(record.name)[:96],
                   'message': message,
                   'meta': None}
            with self._lock:
                self._buffer.append(row)
        except Exception:                     # logging must never raise
            return

    def drain(self):
        with self._lock:
            rows, self._buffer = list(self._buffer), deque(maxlen=self._buffer.maxlen)
        return rows

    def event(self, level, message, *, category='telegram'):
        """Record a bot-level event directly (used for delivery/admin trails)."""
        try:
            row = {'created_at': datetime.utcnow(), 'level': str(level).upper()[:12],
                   'category': category, 'logger': 'app.telegram',
                   'message': redact(message, self._secrets)[:1000], 'meta': None}
            with self._lock:
                self._buffer.append(row)
        except Exception:
            return


def install(config):
    """Attach the handler to the root logger. Returns the handler (or None)."""
    if not getattr(config, 'log_capture_enabled', True):
        return None
    level = getattr(logging, str(getattr(config, 'log_min_level', 'INFO')).upper(), logging.INFO)
    handler = BotLogHandler(capacity=getattr(config, 'log_buffer_size', 500),
                            secrets=getattr(config, 'secrets', ()), min_level=level)
    handler.setLevel(level)
    root = logging.getLogger()
    for existing in list(root.handlers):
        if isinstance(existing, BotLogHandler):
            root.removeHandler(existing)
    root.addHandler(handler)
    if root.level > level:
        root.setLevel(level)
    return handler


def uninstall(handler):
    if handler is None:
        return
    try:
        logging.getLogger().removeHandler(handler)
    except Exception:
        pass


def flush_to_repo(handler, repo, *, max_rows=5000):
    """Persist buffered rows and keep the table bounded. Returns rows written."""
    if handler is None or repo is None:
        return 0
    rows = handler.drain()
    if not rows:
        return 0
    written = repo.add_logs(rows)
    try:
        repo.prune_logs(max_rows)
    except Exception:
        pass
    return written
