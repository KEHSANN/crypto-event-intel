"""Signed, namespaced callback data. Buttons are not an authorization source.

Telegram callback payloads are client-supplied strings and cap at 64 bytes.
Two independent protections:

  1. Every payload is HMAC-signed with a key derived from the bot token, so a
     crafted `adm:promote:42` from a normal user fails signature verification.
  2. A valid signature still proves nothing about permissions: the handler
     re-checks plan, admin status and channel membership server-side on every
     callback. The signature only stops payload tampering and replay onto other
     actions; the access policy stops privilege escalation.
"""
from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass

SEPARATOR = ':'
SIGNATURE_LENGTH = 10
MAX_LENGTH = 64

# Whitelisted actions. Anything else is rejected before reaching a handler.
ACTIONS = {
    'menu', 'news', 'ev', 'fa', 'src', 'rel', 'watch', 'unwatch', 'wl',
    'crit', 'alerts', 'search', 'intel', 'set', 'pref', 'up', 'help', 'acct',
    'pro',                                     # PRO request wizard (NORMAL users)
    'sup',                                     # 📩 Contact Admin
    'chk',                                     # channel membership re-check
    'adm',                                     # admin panel (admin ids only)
}


class CallbackError(ValueError):
    pass


@dataclass(frozen=True)
class Callback:
    action: str
    args: tuple

    def arg(self, index, default=''):
        return self.args[index] if index < len(self.args) else default

    def int_arg(self, index, default=0):
        try:
            return int(self.arg(index, default))
        except (TypeError, ValueError):
            return default


class CallbackCodec:
    def __init__(self, secret):
        # The raw bot token never leaves this object and never reaches a payload.
        self._key = hashlib.sha256(('neuropulse-callback:'+str(secret or '')).encode()).digest()

    def _sign(self, body: str) -> str:
        return hmac.new(self._key, body.encode(), hashlib.sha256).hexdigest()[:SIGNATURE_LENGTH]

    def encode(self, action: str, *args) -> str:
        if action not in ACTIONS:
            raise CallbackError('unknown callback action')
        parts = [action]+[str(a) for a in args]
        if any(SEPARATOR in p for p in parts):
            raise CallbackError('callback argument may not contain the separator')
        body = SEPARATOR.join(parts)
        data = body+SEPARATOR+self._sign(body)
        if len(data.encode()) > MAX_LENGTH:
            raise CallbackError('callback payload exceeds the Telegram limit')
        return data

    def decode(self, data) -> Callback:
        raw = str(data or '')
        if SEPARATOR not in raw:
            raise CallbackError('malformed callback')
        body, signature = raw.rsplit(SEPARATOR, 1)
        if not hmac.compare_digest(signature, self._sign(body)):
            raise CallbackError('callback signature rejected')
        parts = body.split(SEPARATOR)
        action = parts[0]
        if action not in ACTIONS:
            raise CallbackError('unknown callback action')
        return Callback(action, tuple(parts[1:]))
