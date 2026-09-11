"""Server-side channel membership verification.

The Telegram Bot object is injected, so this module imports nothing from
python-telegram-bot and can be unit tested with a fake. A client can never claim
membership: the only source of truth is getChatMember, executed by the bot.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

log = logging.getLogger(__name__)

# 'restricted' members are still in the channel unless is_member is False.
MEMBER_STATUSES = {'creator', 'owner', 'administrator', 'member'}


@dataclass(frozen=True)
class MembershipResult:
    is_member: bool
    status: str = ''
    error: str = ''

    @property
    def verified(self) -> bool:
        """True only when Telegram actually answered. Errors are never a verdict."""
        return not self.error


class MembershipChecker:
    def __init__(self, bot):
        self.bot = bot

    async def check(self, telegram_user_id, channel) -> MembershipResult:
        """One live getChatMember call. No caching happens in here, ever."""
        if not channel:
            return MembershipResult(False, '', 'no channel configured')
        try:
            member = await self.bot.get_chat_member(chat_id=channel, user_id=int(telegram_user_id))
        except Exception as exc:
            # A transport, timeout or permission failure must never grant access.
            # The technical detail stays in the server log; the caller only ever
            # receives the exception type, never a message shown to a user.
            log.warning('membership check failed for user %s on channel %s: %s',
                        telegram_user_id, channel, exc, exc_info=True)
            return MembershipResult(False, 'unknown', type(exc).__name__)
        status = str(getattr(member, 'status', '') or '').lower()
        if status == 'restricted':
            return MembershipResult(bool(getattr(member, 'is_member', False)), status)
        return MembershipResult(status in MEMBER_STATUSES, status)
