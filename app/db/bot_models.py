"""Additive Telegram/bot tables. Nothing existing is altered or dropped.

Design rules followed here:

* No duplicate data. Event text, analysis JSON, sources and importance stay in
  `events` / `analyses`. The only projection is `bot_event_access`, which is a
  derived ACCESS INDEX (importance + alert priority -> tier) so the news browser
  can filter server-side in SQL instead of loading every analysis JSON. It is
  recomputed from pipeline output, never edited by hand.
* No manual paywall flag. There is deliberately no `is_premium` column on any
  news or event table.
* Idempotent delivery. UNIQUE (user_id, event_id, fingerprint) on
  bot_alert_deliveries makes a replayed dispatch a no-op.
* No secrets. No table stores an API key, a bot token or a payment credential;
  `reference` is a free-text human reference only.
"""
from datetime import datetime

from sqlalchemy import (JSON, BigInteger, Boolean, DateTime, Float, ForeignKey, Index,
                        Integer, String, Text, UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base, utcnow


class BotUser(Base):
    __tablename__ = 'bot_users'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Telegram ids outgrew 32 bits: BigInteger, not Integer.
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=True)
    username: Mapped[str] = mapped_column(String(64), default='')
    first_name: Mapped[str] = mapped_column(String(128), default='')
    language_code: Mapped[str] = mapped_column(String(16), default='')
    # NORMAL or PRO. Nothing else is ever written here.
    plan: Mapped[str] = mapped_column(String(16), default='NORMAL', index=True)
    is_banned: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    commands: Mapped[int] = mapped_column(Integer, default=0)


class BotSubscription(Base):
    """PRO subscription history. NORMAL needs no row; absence IS the default plan."""
    __tablename__ = 'bot_subscriptions'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('bot_users.id'), index=True)
    plan: Mapped[str] = mapped_column(String(16), default='PRO')
    status: Mapped[str] = mapped_column(String(16), default='ACTIVE', index=True)
    activated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=True, index=True)
    reference: Mapped[str] = mapped_column(String(128), default='')
    granted_by: Mapped[int] = mapped_column(BigInteger, nullable=True)
    notes: Mapped[str] = mapped_column(Text, default='')
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class BotUserPreference(Base):
    """Custom Filters and notification switches. One row per user."""
    __tablename__ = 'bot_user_preferences'
    user_id: Mapped[int] = mapped_column(ForeignKey('bot_users.id'), primary_key=True)
    assets: Mapped[list] = mapped_column(JSON, default=list)
    event_types: Mapped[list] = mapped_column(JSON, default=list)
    min_priority: Mapped[str] = mapped_column(String(16), default='LOW')
    realtime_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    stickers_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class BotWatchItem(Base):
    __tablename__ = 'bot_watchlist'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('bot_users.id'), index=True)
    kind: Mapped[str] = mapped_column(String(16))   # ASSET/EVENT/PROJECT/INSTITUTION/SOURCE/TYPE
    value: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    __table_args__ = (UniqueConstraint('user_id', 'kind', 'value', name='uq_watch_user_kind_value'),)


class BotLog(Base):
    """Audit trail. Redacted at write time: no tokens, no keys, no message bodies."""
    __tablename__ = 'bot_logs'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('bot_users.id'), nullable=True, index=True)
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(48), index=True)
    outcome: Mapped[str] = mapped_column(String(24), default='ok')
    detail: Mapped[str] = mapped_column(String(280), default='')
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class BotEventAccess(Base):
    """Derived access index: pipeline output -> user access tier.

    Written by the orchestrator hook (and backfilled from `analyses` at startup).
    `tier` is computed by app/telegram/access_policy.py from importance and alert
    priority only; price impact is stored for display and never used to decide.
    """
    __tablename__ = 'bot_event_access'
    event_id: Mapped[int] = mapped_column(ForeignKey('events.id'), primary_key=True)
    analysis_id: Mapped[int] = mapped_column(ForeignKey('analyses.id'), nullable=True)
    tier: Mapped[str] = mapped_column(String(16), default='PUBLIC', index=True)
    importance: Mapped[float] = mapped_column(Float, default=0.0, index=True)
    alert_priority: Mapped[str] = mapped_column(String(16), default='NONE', index=True)
    price_impact: Mapped[str] = mapped_column(String(16), default='UNKNOWN')
    novelty: Mapped[str] = mapped_column(String(16), default='NEW')
    is_critical: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    has_analysis: Mapped[bool] = mapped_column(Boolean, default=False)
    fingerprint: Mapped[str] = mapped_column(String(64), default='')
    policy_version: Mapped[str] = mapped_column(String(32), default='')
    reasons: Mapped[list] = mapped_column(JSON, default=list)
    fanout_status: Mapped[str] = mapped_column(String(16), default='pending', index=True)
    event_updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


Index('ix_access_feed', BotEventAccess.tier, BotEventAccess.event_updated_at)


class BotAlertDelivery(Base):
    """Durable per-user outbox. UNIQUE(user, event, fingerprint) = idempotent."""
    __tablename__ = 'bot_alert_delivery'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('bot_users.id'), index=True)
    event_id: Mapped[int] = mapped_column(ForeignKey('events.id'), index=True)
    analysis_id: Mapped[int] = mapped_column(ForeignKey('analyses.id'), nullable=True)
    priority: Mapped[str] = mapped_column(String(16), default='NONE')
    kind: Mapped[str] = mapped_column(String(24), default='NEW')
    fingerprint: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default='pending', index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    last_error: Mapped[str] = mapped_column(String(250), default='')
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    __table_args__ = (UniqueConstraint('user_id', 'event_id', 'fingerprint',
                                       name='uq_delivery_user_event_fingerprint'),)


class BotSetting(Base):
    """Admin-configurable product settings (PRO price, wallet, duration).

    Key/value so a new knob needs no migration. Nothing secret is stored here:
    the payment wallet is a public address the bot already shows to users.
    """
    __tablename__ = 'bot_settings'
    key: Mapped[str] = mapped_column(String(48), primary_key=True)
    value: Mapped[str] = mapped_column(String(256), default='')
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_by: Mapped[int] = mapped_column(BigInteger, nullable=True)


class BotProRequest(Base):
    """A user's request to be upgraded to PRO, plus the admin decision.

    The plan itself still lives on bot_users / bot_subscriptions: this table only
    records the request, the payment evidence the user supplied and who decided
    it. `screenshot_file_id` is a Telegram file reference, not an image blob.

    Payment evidence is stored WHOLE. `tx_hash` is Text, not a fixed width, because
    a real submission is a 64+ character hash or a full explorer URL with a query
    string; truncating it would hand the admin something unverifiable. `proof_text`
    keeps whatever the user typed, so a request never has to be discarded for
    arriving in the "wrong" shape.
    """
    __tablename__ = 'bot_pro_requests'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('bot_users.id'), index=True)
    plan_requested: Mapped[str] = mapped_column(String(16), default='PRO')
    status: Mapped[str] = mapped_column(String(16), default='PENDING', index=True)
    price_expected: Mapped[float] = mapped_column(Float, default=0.0)
    price_currency: Mapped[str] = mapped_column(String(8), default='USD')
    wallet: Mapped[str] = mapped_column(String(128), default='')
    network: Mapped[str] = mapped_column(String(32), default='')
    duration_days: Mapped[int] = mapped_column(Integer, default=0)
    tx_hash: Mapped[str] = mapped_column(Text, default='')
    proof_text: Mapped[str] = mapped_column(Text, default='')
    screenshot_file_id: Mapped[str] = mapped_column(String(256), default='')
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    submitted_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    decided_by: Mapped[int] = mapped_column(BigInteger, nullable=True)
    decision_note: Mapped[str] = mapped_column(String(280), default='')


Index('ix_pro_request_queue', BotProRequest.status, BotProRequest.id)


class BotChannelMembership(Base):
    """Cache of a server-side Telegram getChatMember result. Never client input."""
    __tablename__ = 'bot_channel_membership'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('bot_users.id'), index=True)
    channel: Mapped[str] = mapped_column(String(128))
    is_member: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(24), default='')
    checked_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    __table_args__ = (UniqueConstraint('user_id', 'channel', name='uq_membership_user_channel'),)
