"""Secret redaction for anything that can reach a Telegram message or bot_logs.

Pure stdlib on purpose: this module is imported by the logging handler, so it
must never pull in SQLAlchemy or python-telegram-bot, and must never raise.
"""
import re

REDACTED = '[redacted]'

# Shapes that must never be printed, even partially.
_PATTERNS = (
    re.compile(r'\b\d{6,12}:[A-Za-z0-9_-]{30,}\b'),                     # telegram bot token
    re.compile(r'\bnvapi-[A-Za-z0-9_-]{12,}\b'),                        # nvidia
    re.compile(r'\b(?:sk|gsk|xai|hf)[-_][A-Za-z0-9_-]{12,}\b'),         # openai-compatible / groq
    re.compile(r'\bAIza[A-Za-z0-9_-]{20,}\b'),                          # google
    re.compile(r'(?i)\b(api[_-]?keys?|token|secret|password|passwd|authorization|bearer|'
               r'access[_-]?token)\b\s*[:=]\s*["\']?([^\s"\',;]{6,})'),
)


def redact(value, extra_secrets=()):
    """Return `value` as text with every known secret shape replaced.

    `extra_secrets` should be the live configured keys: exact matches are removed
    first, so a key that matches no pattern still never leaks.
    """
    try:
        text = value if isinstance(value, str) else str(value)
    except Exception:
        return REDACTED
    for secret in extra_secrets or ():
        secret = str(secret or '')
        if len(secret) >= 6:
            text = text.replace(secret, REDACTED)
    for pattern in _PATTERNS:
        if pattern.groups >= 2:
            text = pattern.sub(lambda m: f'{m.group(1)}={REDACTED}', text)
        else:
            text = pattern.sub(REDACTED, text)
    return text


def scrub_mapping(data, extra_secrets=()):
    """Redact a flat mapping: sensitive-looking keys lose their value entirely."""
    out = {}
    for key, value in (data or {}).items():
        name = str(key)
        if re.search(r'(?i)key|token|secret|password|auth', name):
            out[name] = REDACTED
            continue
        out[name] = redact(value, extra_secrets) if isinstance(value, str) else value
    return out


def safe_error(exc, extra_secrets=()):
    """User/log safe error text: exception type plus a short redacted message."""
    if exc is None:
        return ''
    name = type(exc).__name__ if isinstance(exc, BaseException) else 'Error'
    message = redact(str(exc), extra_secrets)[:200]
    return f'{name}: {message}' if message else name
