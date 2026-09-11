"""Telegram product tables.

Additive only. Every table is new and prefixed `bot_`; no existing column, table
or index is modified, so `Base.metadata.create_all()` (already called by
`Database.__init__`) is the whole migration. Event and Analysis data is never
duplicated here: the bot stores identity, entitlement and delivery state, and
reads intelligence from the existing pipeline tables.
"""
from datetime import datetime

from sqlalchemy import (JSON, BigInteger, Boolean, DateTime, Float, ForeignKey, Index,
                        Integer, String, Text, UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from ..db.models import Base, utcnow

# user.status
STATUS_ACTIVE = 'ACTIVE'
STATUS_BANNED = 'BANNED'
STATUS_BLOCKED = 'BLOCKED'          # user blocked the bot in Telegram
STATUS_DELETED = 'DELETED'


class BotUser(Base):
    __tablename__ = 'bot_users'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=True)
    username: Mapped[str] = mapped_column(String(64), default='')
    first_name: Mapped[str] = mapped_column(String(128), default='')
    last_name: Mapped[str] = mapped_column(String(128), default='')
    language_code: Mapped[str] = mapped_column(String(16), default='')
    status: Mapped[str] = mapped_column(String(16), default=STATUS_ACTIVE, index=True)
    plan: Mapped[str] = mapped_column(String(16), default='FREE', index=True)
    is_trial: Mapped[bool] = mapped_column(Boolean, default=False)
    subscription_started_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    subscription_expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    alerts_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    preferred_assets: Mapped[list] = mapped_column(JSON, default=list)
    preferred_event_types: Mapped[list] = mapped_column(JSON, default=list)
    min_priority: Mapped[str] = mapped_column(String(16), default='')
    regions: Mapped[list] = mapped_column(JSON, default=list)
    language: Mapped[str] = mapped_column(String(8), default='en')
    alerts_received: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str] = mapped_column(Text, default='')


class BotSubscription(Base):
    """Subscription history. One row per grant/renewal, never overwritten."""
    __tablename__ = 'bot_subscriptions'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('bot_users.id'), index=True)
    plan: Mapped[str] = mapped_column(String(16), default='FREE')
    status: Mapped[str] = mapped_column(String(16), default='ACTIVE', index=True)
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    currency: Mapped[str] = mapped_column(String(8), default='USD')
    source: Mapped[str] = mapped_column(String(24), default='admin')   # admin / trial / payment
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    created_by: Mapped[int] = mapped_column(BigInteger, nullable=True)
    note: Mapped[str] = mapped_column(Text, default='')


class BotAlertPreference(Base):
    """Extended alert preferences (one row per user)."""
    __tablename__ = 'bot_alert_preferences'
    user_id: Mapped[int] = mapped_column(ForeignKey('bot_users.id'), primary_key=True)
    watchlist_alerts: Mapped[bool] = mapped_column(Boolean, default=True)
    quiet_from_hour: Mapped[int] = mapped_column(Integer, nullable=True)
    quiet_to_hour: Mapped[int] = mapped_column(Integer, nullable=True)
    daily_cap_override: Mapped[int] = mapped_column(Integer, nullable=True)
    novelty_filter: Mapped[list] = mapped_column(JSON, default=list)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class BotUserPreference(Base):
    """Free-form UI preferences (key/value), so new toggles need no migration."""
    __tablename__ = 'bot_user_preferences'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('bot_users.id'), index=True)
    key: Mapped[str] = mapped_column(String(48))
    value: Mapped[dict] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    __table_args__ = (UniqueConstraint('user_id', 'key', name='uq_bot_pref'),)


class BotWatchlist(Base):
    __tablename__ = 'bot_watchlists'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('bot_users.id'), index=True)
    kind: Mapped[str] = mapped_column(String(12), default='KEYWORD')     # ASSET/EVENT/KEYWORD
    value: Mapped[str] = mapped_column(String(128))
    label: Mapped[str] = mapped_column(String(128), default='')
    hits: Mapped[int] = mapped_column(Integer, default=0)
    last_hit_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    __table_args__ = (UniqueConstraint('user_id', 'kind', 'value', name='uq_bot_watch'),)


class BotAdminAction(Base):
    """Audit trail for every state change an admin makes from Telegram."""
    __tablename__ = 'bot_admin_actions'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    admin_telegram_id: Mapped[int] = mapped_column(BigInteger, index=True)
    action: Mapped[str] = mapped_column(String(48), index=True)
    target_type: Mapped[str] = mapped_column(String(24), default='')
    target_id: Mapped[str] = mapped_column(String(48), default='')
    payload: Mapped[dict] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class BotLog(Base):
    """Operational log tail, readable from the admin panel. Secrets are redacted
    before insertion (see app/telegram/logbus.py)."""
    __tablename__ = 'bot_logs'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    level: Mapped[str] = mapped_column(String(12), default='INFO', index=True)
    category: Mapped[str] = mapped_column(String(16), default='system', index=True)
    logger: Mapped[str] = mapped_column(String(96), default='')
    message: Mapped[str] = mapped_column(Text, default='')
    meta: Mapped[dict] = mapped_column(JSON, nullable=True)


class BotAlertDelivery(Base):
    """Per-user delivery of an alert already emitted by AlertOutbox.

    The pipeline outbox stays the single source of alert generation; this table
    only tracks fan-out to subscribers so delivery is durable and retryable.
    """
    __tablename__ = 'bot_alert_deliveries'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey('bot_users.id'), index=True)
    analysis_id: Mapped[int] = mapped_column(Integer, nullable=True, index=True)
    event_id: Mapped[int] = mapped_column(Integer, nullable=True, index=True)
    outbox_id: Mapped[int] = mapped_column(Integer, nullable=True)
    kind: Mapped[str] = mapped_column(String(12), default='ALERT')
    priority: Mapped[str] = mapped_column(String(12), default='NORMAL', index=True)
    text: Mapped[str] = mapped_column(Text, default='')
    sticker_slot: Mapped[str] = mapped_column(String(24), default='')
    status: Mapped[str] = mapped_column(String(12), default='pending', index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    due_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str] = mapped_column(String(250), default='')
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    __table_args__ = (UniqueConstraint('user_id', 'analysis_id', 'kind', name='uq_bot_delivery'),)


class BotPlan(Base):
    """DB-side plan limits. Seeded from BotConfig; DB values win when present."""
    __tablename__ = 'bot_plans'
    code: Mapped[str] = mapped_column(String(16), primary_key=True)
    title: Mapped[str] = mapped_column(String(48), default='')
    emoji: Mapped[str] = mapped_column(String(8), default='🎫')
    delay_minutes: Mapped[int] = mapped_column(Integer, default=0)
    daily_alert_limit: Mapped[int] = mapped_column(Integer, default=0)
    min_priority: Mapped[str] = mapped_column(String(12), default='NORMAL')
    price: Mapped[float] = mapped_column(Float, default=0.0)
    duration_days: Mapped[int] = mapped_column(Integer, default=30)
    features: Mapped[list] = mapped_column(JSON, default=list)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


Index('ix_bot_delivery_due', BotAlertDelivery.status, BotAlertDelivery.due_at)
Index('ix_bot_logs_tail', BotLog.category, BotLog.level, BotLog.id)
