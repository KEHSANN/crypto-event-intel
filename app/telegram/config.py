"""Telegram product configuration.

Separate from app/config.py on purpose: the pipeline configuration keeps its own
validation contract, and nothing here can break `Settings.validate()`.

Rules honoured by this module:
  * no token, key or sticker id is hardcoded; everything is read from the env,
  * every plan limit is configurable (env defaults, DB overrides via bot_plans),
  * absent configuration degrades to a safe default instead of raising.
"""
import os
from dataclasses import dataclass, field, replace
from typing import Dict, Tuple

try:                                    # pragma: no cover - convenience only
    from dotenv import load_dotenv
    load_dotenv()
except Exception:                       # pragma: no cover
    pass

PRIORITIES = ('NONE', 'LOW', 'NORMAL', 'HIGH', 'CRITICAL')

# Feature flags gate UI, not pipeline behaviour.
F_REALTIME = 'realtime'
F_SEARCH = 'search'
F_WATCHLIST = 'watchlist'
F_FULL_ANALYSIS = 'full_analysis'
F_RELATED = 'related_events'
F_CUSTOM_FILTERS = 'custom_filters'
F_ADVANCED = 'advanced_intelligence'
F_PRIORITY_CRITICAL = 'priority_critical'
ALL_FEATURES = (F_REALTIME, F_SEARCH, F_WATCHLIST, F_FULL_ANALYSIS, F_RELATED,
                F_CUSTOM_FILTERS, F_ADVANCED, F_PRIORITY_CRITICAL)


def _env(name, default=''):
    return (os.getenv(name) or '').strip() or default


def _env_int(name, default):
    try:
        return int(_env(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_float(name, default):
    try:
        return float(_env(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_bool(name, default=False):
    value = _env(name, str(default)).lower()
    if value in {'true', '1', 'yes', 'on'}:
        return True
    if value in {'false', '0', 'no', 'off'}:
        return False
    return default


def _env_list(name, default=''):
    return [v.strip() for v in _env(name, default).split(',') if v.strip()]


def _env_ids(name):
    out = []
    for item in _env_list(name):
        try:
            out.append(int(item))
        except ValueError:
            continue
    return tuple(dict.fromkeys(out))


def _priority(value, default):
    value = str(value or '').upper()
    return value if value in PRIORITIES else default


@dataclass(frozen=True)
class PlanSpec:
    code: str
    title: str
    emoji: str = '🎫'
    delay_minutes: int = 0
    daily_alert_limit: int = 0          # 0 = unlimited
    min_priority: str = 'NORMAL'        # floor enforced by the plan
    price: float = 0.0
    duration_days: int = 30
    features: frozenset = frozenset()

    def has(self, feature):
        return feature in self.features

    def as_dict(self):
        return {'code': self.code, 'title': self.title, 'emoji': self.emoji,
                'delay_minutes': self.delay_minutes, 'daily_alert_limit': self.daily_alert_limit,
                'min_priority': self.min_priority, 'price': self.price,
                'duration_days': self.duration_days, 'features': sorted(self.features)}


DEFAULT_PLANS = (
    PlanSpec('FREE', 'Free', '🆓', delay_minutes=30, daily_alert_limit=5,
             min_priority='HIGH', price=0.0, duration_days=0,
             features=frozenset()),
    PlanSpec('PRO', 'Pro', '💎', delay_minutes=0, daily_alert_limit=0,
             min_priority='NORMAL', price=29.0, duration_days=30,
             features=frozenset({F_REALTIME, F_SEARCH, F_WATCHLIST, F_FULL_ANALYSIS, F_RELATED})),
    PlanSpec('ELITE', 'Elite', '👑', delay_minutes=0, daily_alert_limit=0,
             min_priority='LOW', price=99.0, duration_days=30,
             features=frozenset(ALL_FEATURES)),
)

# Sticker slots. Values are Telegram file_ids and stay outside the code base.
STICKER_SLOTS = ('critical_security', 'major_bullish', 'major_bearish', 'breaking')


@dataclass
class BotConfig:
    admin_ids: Tuple[int, ...] = ()
    alert_chat_id: str = ''
    broadcast_to_channel: bool = True
    fanout_enabled: bool = True
    auto_register_users: bool = True
    default_plan: str = 'FREE'
    trial_days: int = 0
    plans: Dict[str, PlanSpec] = field(default_factory=dict)
    stickers_enabled: bool = False
    stickers: Dict[str, str] = field(default_factory=dict)
    page_size: int = 5
    log_page_size: int = 12
    admin_page_size: int = 8
    rate_limit_per_minute: int = 30
    rate_limit_burst: int = 12
    delivery_interval_seconds: int = 20
    delivery_batch: int = 25
    delivery_max_attempts: int = 5
    log_capture_enabled: bool = True
    log_min_level: str = 'INFO'
    log_max_rows: int = 5000
    log_buffer_size: int = 500
    watchlist_max: int = 25
    search_result_limit: int = 8
    secrets: Tuple[str, ...] = ()
    language: str = 'en'
    brand: str = 'NeuroPulse'

    # ---------------- loading ----------------
    @classmethod
    def load(cls, settings=None):
        cfg = cls()
        cfg.admin_ids = _env_ids('TELEGRAM_ADMIN_IDS')
        cfg.alert_chat_id = getattr(settings, 'telegram_alert_chat_id', '') or _env('TELEGRAM_ALERT_CHAT_ID')
        cfg.broadcast_to_channel = _env_bool('BOT_BROADCAST_TO_CHANNEL', True)
        cfg.fanout_enabled = _env_bool('BOT_FANOUT_ENABLED', True)
        cfg.auto_register_users = _env_bool('BOT_AUTO_REGISTER_USERS', True)
        cfg.default_plan = _env('BOT_DEFAULT_PLAN', 'FREE').upper()
        cfg.trial_days = max(0, _env_int('BOT_TRIAL_DAYS', 0))
        cfg.plans = {p.code: cls._plan_from_env(p) for p in DEFAULT_PLANS}
        cfg.stickers_enabled = _env_bool('BOT_STICKERS_ENABLED', False)
        cfg.stickers = cls._stickers_from_env()
        cfg.page_size = max(1, min(20, _env_int('BOT_PAGE_SIZE', 5)))
        cfg.log_page_size = max(3, min(40, _env_int('BOT_LOG_PAGE_SIZE', 12)))
        cfg.admin_page_size = max(3, min(25, _env_int('BOT_ADMIN_PAGE_SIZE', 8)))
        cfg.rate_limit_per_minute = max(1, _env_int('BOT_RATE_LIMIT_PER_MINUTE', 30))
        cfg.rate_limit_burst = max(1, _env_int('BOT_RATE_LIMIT_BURST', 12))
        cfg.delivery_interval_seconds = max(5, _env_int('BOT_DELIVERY_INTERVAL_SECONDS', 20))
        cfg.delivery_batch = max(1, min(100, _env_int('BOT_DELIVERY_BATCH', 25)))
        cfg.delivery_max_attempts = max(1, min(20, _env_int('BOT_DELIVERY_MAX_ATTEMPTS', 5)))
        cfg.log_capture_enabled = _env_bool('BOT_LOG_CAPTURE', True)
        cfg.log_min_level = _env('BOT_LOG_MIN_LEVEL', 'INFO').upper()
        cfg.log_max_rows = max(200, _env_int('BOT_LOG_MAX_ROWS', 5000))
        cfg.log_buffer_size = max(50, _env_int('BOT_LOG_BUFFER', 500))
        cfg.watchlist_max = max(1, _env_int('BOT_WATCHLIST_MAX', 25))
        cfg.search_result_limit = max(1, min(20, _env_int('BOT_SEARCH_LIMIT', 8)))
        cfg.language = _env('BOT_LANGUAGE', 'en')
        cfg.brand = _env('BOT_BRAND', 'NeuroPulse')
        cfg.secrets = cls._secrets_from(settings)
        if cfg.default_plan not in cfg.plans:
            cfg.default_plan = 'FREE'
        return cfg

    @staticmethod
    def _plan_from_env(plan):
        prefix = 'BOT_PLAN_' + plan.code
        features = _env_list(prefix + '_FEATURES')
        return replace(
            plan,
            title=_env(prefix + '_TITLE', plan.title),
            emoji=_env(prefix + '_EMOJI', plan.emoji),
            delay_minutes=max(0, _env_int(prefix + '_DELAY_MINUTES', plan.delay_minutes)),
            daily_alert_limit=max(0, _env_int(prefix + '_DAILY_LIMIT', plan.daily_alert_limit)),
            min_priority=_priority(_env(prefix + '_MIN_PRIORITY', plan.min_priority), plan.min_priority),
            price=max(0.0, _env_float(prefix + '_PRICE', plan.price)),
            duration_days=max(0, _env_int(prefix + '_DAYS', plan.duration_days)),
            features=frozenset(f for f in features if f in ALL_FEATURES) if features else plan.features,
        )

    @staticmethod
    def _stickers_from_env():
        stickers = {}
        for slot in STICKER_SLOTS:
            value = _env('BOT_STICKER_' + slot.upper())
            if value:
                stickers[slot] = value
        for pair in _env_list('BOT_STICKERS'):
            if '=' in pair:
                slot, file_id = pair.split('=', 1)
                slot, file_id = slot.strip().lower(), file_id.strip()
                if slot and file_id:
                    stickers[slot] = file_id
        return stickers

    @staticmethod
    def _secrets_from(settings):
        secrets = []
        for name in ('telegram_bot_token', 'parallel_api_key', 'tg_api_hash'):
            value = getattr(settings, name, '')
            if value:
                secrets.append(value)
        for name in ('gemini_keys', 'groq_keys', 'nvidia_keys'):
            secrets.extend(getattr(settings, name, []) or [])
        return tuple(dict.fromkeys(s for s in secrets if s))

    # ---------------- helpers ----------------
    def plan(self, code):
        code = str(code or '').upper()
        return self.plans.get(code) or self.plans.get(self.default_plan) or DEFAULT_PLANS[0]

    def is_admin(self, telegram_user_id):
        """Server-side admin check. The only place admin identity is decided."""
        try:
            uid = int(telegram_user_id)
        except (TypeError, ValueError):
            return False
        if uid in self.admin_ids:
            return True
        # Backward compatibility: a private alert chat id is its owner's user id.
        chat = str(self.alert_chat_id or '')
        return bool(chat) and chat.lstrip('-').isdigit() and not chat.startswith('-') and int(chat) == uid

    def sticker(self, slot):
        if not self.stickers_enabled:
            return None
        return self.stickers.get(str(slot or '').lower()) or None

    def warnings(self):
        out = []
        if not self.admin_ids:
            out.append('TELEGRAM_ADMIN_IDS is empty: the admin panel falls back to the alert chat owner only.')
        if self.stickers_enabled and not self.stickers:
            out.append('BOT_STICKERS_ENABLED is on but no sticker file_id is configured; stickers stay off.')
        if not self.alert_chat_id and not self.fanout_enabled:
            out.append('No alert chat and no fan-out: alerts would have nowhere to go.')
        return out
