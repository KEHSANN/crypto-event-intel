"""What counts as a search query. NO angle brackets anywhere, ever.

Search is a STATE, not a syntax:

    user taps 🔎 Search   -> the bot remembers "this user is entering a query"
    the NEXT message      -> that message IS the query, verbatim
    after the search runs -> the state is cleared

    BTC                   -> search "BTC"          (while in the search state)
    Ethereum ETF approval -> search "Ethereum ETF approval"
    BTC                   -> NOT a search          (outside the search state)

Nothing in the product requires `<` or `>`. If a user still sends `<BTC>` out of
old habit the wrapper is simply stripped, never demanded and never explained.

This module is pure: one raw message in, a classification out. It knows nothing
about Telegram, plans, the database or the search backend, and it never decides
*whether* the user is in the search state (see ui_state.py) - only whether the
text they sent can be used as a query.
"""
from __future__ import annotations

from dataclasses import dataclass

# One character is a legitimate query ("X"), so only empty input is refused.
MIN_LENGTH = 1
# A query far longer than this is a pasted article, not a search term.
MAX_LENGTH = 128

# Outcomes. Only OK ever reaches the search backend.
OK = 'ok'
EMPTY = 'empty'                  # nothing, or whitespace only
TOO_LONG = 'too_long'
NOT_SEARCH = 'not_search'        # a slash command: routed by its own handler

REJECTED = (EMPTY, TOO_LONG)


@dataclass(frozen=True)
class SearchQuery:
    status: str
    query: str = ''

    @property
    def is_search(self) -> bool:
        return self.status == OK

    @property
    def is_rejected(self) -> bool:
        """In the search state, but this text cannot be used as a query yet."""
        return self.status in REJECTED

    @property
    def reason(self) -> str:
        return {
            EMPTY: 'Send the text you want to search for.',
            TOO_LONG: f'Keep the query under {MAX_LENGTH} characters.',
        }.get(self.status, '')


# Historical name, kept so nothing that imported it breaks.
SearchInput = SearchQuery


def _strip_legacy_brackets(body: str) -> str:
    """Tolerate the old `<query>` habit. It is never required, never taught."""
    while len(body) >= 2 and body.startswith('<') and body.endswith('>'):
        body = body[1:-1].strip()
    return body


def parse(text) -> SearchQuery:
    """Classify one raw message as a query. Never raises."""
    body = ('' if text is None else str(text)).strip()
    # Slash commands are routed by their own handlers and are never a query.
    if body.startswith('/'):
        return SearchQuery(NOT_SEARCH)
    body = _strip_legacy_brackets(body)
    # A query is one line: collapse newlines and repeated spaces.
    query = ' '.join(body.split())
    if len(query) < MIN_LENGTH:
        return SearchQuery(EMPTY)
    if len(query) > MAX_LENGTH:
        return SearchQuery(TOO_LONG)
    return SearchQuery(OK, query)


def looks_like_search(text) -> bool:
    """Usable AS a query. Says nothing about whether a search SHOULD run."""
    return parse(text).is_search
