"""Emoji and sticker policy. At most ONE sticker per alert, and only if enabled.

Emoji are always safe (plain text). Sticker file ids come from config; when no
id is configured for a class the alert simply goes out without a sticker.
"""
from __future__ import annotations

from .access_policy import PRIORITY_CRITICAL, normalize_priority

PRIORITY_EMOJI = {'CRITICAL': '🚨', 'HIGH': '🔥', 'NORMAL': '🟡', 'LOW': '🟡', 'NONE': '⚪️'}

TYPE_EMOJI = {
    'EXCHANGE_HACK': '🔐', 'SECURITY_INCIDENT': '🔐',
    'REGULATION': '⚖️', 'LEGAL_ACTION': '⚖️',
    'INSTITUTIONAL_ADOPTION': '🏦', 'ETF_APPROVAL': '🏦', 'ETF_FLOWS': '🏦',
    'STABLECOIN': '🏦', 'LIQUIDATION': '🏦',
    'MACRO': '🏢', 'MINING': '🏢', 'FUNDING': '🏢', 'PARTNERSHIP': '🏢',
}

DIRECTION_EMOJI = {'BULLISH': '🚀', 'BEARISH': '🔻', 'NEUTRAL': '⚪️', 'MIXED': '🔀'}
NOVELTY_EMOJI = {'NEW': '🆕', 'INCREMENTAL': '➕', 'ALREADY_PRICED': '📉', 'STALE': '🕗'}

TYPE_LABEL = {
    'EXCHANGE_HACK': 'EXCHANGE HACK', 'SECURITY_INCIDENT': 'SECURITY INCIDENT',
    'REGULATION': 'REGULATION', 'LEGAL_ACTION': 'LEGAL ACTION',
    'ETF_APPROVAL': 'ETF DECISION', 'ETF_FLOWS': 'ETF FLOWS',
    'INSTITUTIONAL_ADOPTION': 'INSTITUTIONAL', 'STABLECOIN': 'STABLECOIN',
    'MACRO': 'MACRO', 'LIQUIDATION': 'LIQUIDATION',
}


def priority_emoji(priority) -> str:
    return PRIORITY_EMOJI.get(normalize_priority(priority), '⚪️')


def type_emoji(event_type) -> str:
    return TYPE_EMOJI.get(str(event_type or '').upper(), '📰')


def type_label(event_type) -> str:
    kind = str(event_type or 'EVENT').upper()
    return TYPE_LABEL.get(kind, kind.replace('_', ' '))


def direction_emoji(direction) -> str:
    return DIRECTION_EMOJI.get(str(direction or '').upper(), '')


def novelty_emoji(novelty) -> str:
    return NOVELTY_EMOJI.get(str(novelty or 'NEW').upper(), '')


def sticker_for(priority, event_type=None, settings=None, user_enabled=True) -> str:
    """Return at most one sticker file id, or '' when stickers are off/unmapped."""
    if settings is None or not getattr(settings, 'bot_stickers_enabled', False) or not user_enabled:
        return ''
    mapping = getattr(settings, 'bot_sticker_ids', None) or {}
    priority = normalize_priority(priority)
    # Priority wins over event class: one sticker, chosen deterministically.
    for key in (priority, str(event_type or '').upper(), 'DEFAULT'):
        value = str(mapping.get(key) or '').strip()
        if value:
            return value
    return ''


def is_critical(priority) -> bool:
    return normalize_priority(priority) == PRIORITY_CRITICAL
