"""Per-user, single-slot UI state for the two flows that read a free message.

Only two flows in the product ever need to know what a user's NEXT message is
about:

  * 🔎 Search        -> the next message is the search query
  * 💎 Request PRO   -> the next message(s) are payment proof
  * 📩 Contact Admin -> the next message is forwarded to the administrator

Everything else is a button, so the store is deliberately minimal: in-process,
one slot per Telegram user, with a TTL so an abandoned flow expires instead of
turning a later "hello" into a search. It stores no message bodies, no
credentials and no plan information, and it grants nothing: every handler still
re-checks the plan and the admin list server-side.

Pure Python: no Telegram, no database, no settings.
"""
from __future__ import annotations

import time

STATE_SEARCH = 'search'
STATE_PRO_PROOF = 'pro_proof'
STATE_CONTACT = 'contact'
STATES = (STATE_SEARCH, STATE_PRO_PROOF, STATE_CONTACT)

# Long enough to paste a transaction hash, short enough that a forgotten flow
# does not silently swallow tomorrow's message.
DEFAULT_TTL_SECONDS = 900


class UiStateStore:
    """One optional state per user, with expiry. Not a session, not an auth cache."""

    def __init__(self, ttl_seconds=DEFAULT_TTL_SECONDS, clock=time.monotonic):
        self.ttl = max(1, int(ttl_seconds or DEFAULT_TTL_SECONDS))
        self._clock = clock
        self._slots = {}

    # ------------------------------------------------------------- internals
    @staticmethod
    def _key(user_id):
        try:
            return int(user_id)
        except (TypeError, ValueError):
            return str(user_id or '')

    def _live(self, user_id):
        slot = self._slots.get(self._key(user_id))
        if slot is None:
            return None
        if self._clock() - slot['at'] > self.ttl:
            self._slots.pop(self._key(user_id), None)
            return None
        return slot

    # ---------------------------------------------------------------- public
    def set(self, user_id, state, data=None):
        """Enter a state. A user is never in two states at once."""
        if state not in STATES:
            raise ValueError('unknown ui state: '+str(state))
        self._slots[self._key(user_id)] = {'state': state, 'data': dict(data or {}),
                                           'at': self._clock()}
        return state

    def get(self, user_id) -> str:
        slot = self._live(user_id)
        return slot['state'] if slot else ''

    def data(self, user_id) -> dict:
        slot = self._live(user_id)
        return dict(slot['data']) if slot else {}

    def is_active(self, user_id, state) -> bool:
        return self.get(user_id) == state

    def clear(self, user_id, state=None) -> bool:
        """Drop the state. With `state`, only that one is dropped."""
        current = self.get(user_id)
        if not current or (state is not None and current != state):
            return False
        self._slots.pop(self._key(user_id), None)
        return True

    def touch(self, user_id) -> bool:
        """Restart the TTL while a multi-message flow is still in progress."""
        slot = self._live(user_id)
        if slot is None:
            return False
        slot['at'] = self._clock()
        return True

    def active_count(self) -> int:
        return sum(1 for key in list(self._slots) if self._live(key))
