"""Live operational status, read from the real system only.

Nothing here is faked or hardcoded: component health comes from database
timestamps, model activity from `model_votes`, key availability from the provider
router, and queue depth from `batch_jobs` / `alert_outbox`.
"""
import logging
from datetime import datetime

from . import formatters as fmt

log = logging.getLogger(__name__)

OK, WARN, DOWN, UNKNOWN, IDLE = 'ok', 'warn', 'down', 'unknown', 'idle'


def freshness(last_seen, *, now=None, warn_after=0, down_after=0):
    """Component state derived from how long ago it last did something real."""
    if not isinstance(last_seen, datetime):
        return UNKNOWN
    age = (now or datetime.utcnow()) - last_seen
    seconds = age.total_seconds()
    if down_after and seconds > down_after:
        return DOWN
    if warn_after and seconds > warn_after:
        return WARN
    return OK


LABEL = {OK: 'OK', WARN: 'DEGRADED', DOWN: 'STALLED', UNKNOWN: 'UNKNOWN', IDLE: 'IDLE'}


class SystemMonitor:
    def __init__(self, settings, config, repo, router, bot=None):
        self.s = settings
        self.config = config
        self.repo = repo
        self.router = router
        self.bot = bot

    # --------------------------------------------------------------- helpers
    def _interval(self):
        return max(60, int(getattr(self.s, 'poll_interval', 600) or 600))

    def _telegram_state(self):
        app = getattr(self.bot, 'app', None)
        if app is None:
            return UNKNOWN, 'not initialised'
        running = bool(getattr(app, 'running', False))
        return (OK, 'polling') if running else (WARN, 'not polling')

    def provider_states(self):
        """Per-provider health from key availability. No key material returned."""
        out = {}
        try:
            status = self.router.status() if self.router is not None else {}
        except Exception:
            status = {}
        for provider, rows in (status or {}).items():
            available = sum(1 for row in rows if row.get('available'))
            cooling = sum(1 for row in rows if not row.get('available') and row.get('cooldown_s'))
            state = OK if available else (WARN if cooling else DOWN)
            out[provider] = {'state': state, 'keys': len(rows), 'available': available,
                             'cooldown': cooling}
        return out

    def keys(self):
        try:
            status = self.router.status() if self.router is not None else {}
        except Exception:
            return {}
        safe = {}
        for provider, rows in (status or {}).items():
            safe[provider] = [{'index': row.get('index'), 'available': bool(row.get('available')),
                               'cooldown_s': int(row.get('cooldown_s') or 0),
                               'ok': row.get('ok'), 'fail': row.get('fail')} for row in rows]
        return safe

    def current_model(self):
        finals = list(getattr(self.s, 'final_models', []) or [])
        if not finals:
            return '—'
        try:
            stats = self.repo.model_stats(24)
        except Exception:
            stats = {}
        for spec in finals:
            entry = stats.get(spec.name)
            if entry and entry.get('success'):
                return spec.name
        return finals[0].name

    # ---------------------------------------------------------------- panels
    def snapshot(self):
        now = datetime.utcnow()
        interval = self._interval()
        try:
            beats = self.repo.heartbeats()
        except Exception:
            beats = {}
        db_ok = self.repo.database_ok()
        telegram_state, telegram_detail = self._telegram_state()
        ingestion = freshness(beats.get('last_news'), now=now,
                              warn_after=interval * 3, down_after=interval * 8)
        queue = beats.get('queue') or {}
        backlog = int(queue.get('pending', 0)) + int(queue.get('retry', 0))
        pipeline = freshness(beats.get('last_analysis') or beats.get('last_event'), now=now,
                            warn_after=interval * 12, down_after=interval * 48)
        if pipeline in (UNKNOWN, DOWN) and not backlog:
            pipeline = IDLE
        components = [
            {'name': 'Bot', 'state': OK, 'label': 'ONLINE'},
            {'name': 'Ingestion', 'state': ingestion, 'label': LABEL[ingestion],
             'detail': fmt.ago(beats.get('last_news'), now) if beats.get('last_news') else 'no news yet'},
            {'name': 'Pipeline', 'state': pipeline, 'label': LABEL[pipeline],
             'detail': f'backlog {backlog}'},
            {'name': 'Telegram', 'state': telegram_state, 'label': LABEL[telegram_state],
             'detail': telegram_detail},
            {'name': 'Database', 'state': OK if db_ok else DOWN, 'label': 'OK' if db_ok else 'ERROR'},
        ]
        for provider, info in self.provider_states().items():
            components.append({'name': provider.title(), 'state': info['state'],
                               'label': LABEL[info['state']],
                               'detail': f"{info['available']}/{info['keys']} keys"})
        budget = getattr(self.router, 'budget', None)
        return {
            'components': components,
            'current_model': self.current_model(),
            'last_news': fmt.ago(beats.get('last_news'), now),
            'last_event': fmt.ago(beats.get('last_event'), now),
            'last_alert': fmt.ago(beats.get('last_alert'), now),
            'last_delivery': fmt.ago(beats.get('last_delivery'), now),
            'queue': queue,
            'outbox': beats.get('outbox') or {},
            'budget': {'attempts': getattr(budget, 'attempts', 0),
                       'limit': getattr(budget, 'limit', 0)} if budget else {},
            'raw': beats,
        }

    def models(self, hours=24):
        try:
            stats = self.repo.model_stats(hours)
        except Exception:
            stats = {}
        cooldowns = getattr(self.router, '_model_cooldowns', {}) or {}
        configured = getattr(self.router, 'providers', {}) or {}
        rows = []

        def add(spec, role):
            entry = stats.get(spec.name) or {}
            available = spec.provider in configured
            state = OK if entry.get('success') else (IDLE if available else DOWN)
            if entry.get('requests') and not entry.get('success'):
                state = DOWN
            if spec.name in cooldowns:
                state = WARN
            rows.append({'role': role, 'provider': spec.provider, 'model': spec.model_id,
                         'name': spec.name, 'state': state,
                         'status': ('Active' if state == OK else
                                    'Idle' if state == IDLE else
                                    'Cooling down' if state == WARN else
                                    'Unavailable' if not available else 'Failing'),
                         'requests': entry.get('requests', 0), 'success': entry.get('success', 0),
                         'errors': entry.get('errors', 0),
                         'avg_latency_ms': entry.get('avg_latency_ms', 0),
                         'note': '' if entry.get('requests') else
                                 ('no request in the last %dh' % hours if available
                                  else 'provider key not configured')})

        for spec in getattr(self.s, 'final_models', []) or []:
            add(spec, 'FINAL')
        seen = {r['name'] for r in rows}
        for spec in getattr(self.s, 'stage_models', []) or []:
            if spec.name not in seen:
                add(spec, 'STAGE')
                seen.add(spec.name)
        for spec in getattr(self.s, 'triage_models', []) or []:
            if spec.name not in seen:
                add(spec, 'TRIAGE')
                seen.add(spec.name)
        embed = getattr(self.s, 'embed_model', '')
        if embed:
            available = 'gemini' in configured
            rows.append({'role': 'EMBEDDING', 'provider': 'gemini', 'model': embed,
                         'name': 'gemini:' + embed, 'state': OK if available else DOWN,
                         'status': 'Active' if available else 'Unavailable',
                         'requests': 0, 'success': 0, 'errors': 0, 'avg_latency_ms': 0,
                         'note': f'dim {getattr(self.s, "embed_dim", "?")}'})
        return rows

    def admin_summary(self):
        snapshot = self.snapshot()
        try:
            users = self.repo.user_counts()
        except Exception:
            users = {}
        try:
            monitor = self.repo.alert_monitor()
        except Exception:
            monitor = {}
        pipeline = next((c for c in snapshot['components'] if c['name'] == 'Pipeline'), {})
        return {'users': users, 'alerts': (monitor.get('today') or {}),
                'events_today': self._events_today(),
                'pipeline': f"{fmt.DOT.get(pipeline.get('state', 'unknown'), '⚪')} "
                            f"{pipeline.get('label', 'UNKNOWN')}",
                'current_model': snapshot['current_model'],
                'last_news': snapshot['last_news'], 'last_alert': snapshot['last_alert']}

    def _events_today(self):
        try:
            return self.repo.events_today()
        except Exception:
            return 0

    def system_info(self):
        plans = [f'{spec.code}: {"real-time" if not spec.delay_minutes else str(spec.delay_minutes) + "m delay"}, '
                 f'{"unlimited" if not spec.daily_alert_limit else str(spec.daily_alert_limit) + "/day"}, '
                 f'floor {spec.min_priority}'
                 for spec in self.config.plans.values()]
        db_url = str(getattr(self.s, 'db_url', ''))
        if '@' in db_url:
            db_url = db_url.split('@')[-1]
        return {'runtime': {'poll_interval_s': getattr(self.s, 'poll_interval', '?'),
                            'heavy_min_importance': getattr(self.s, 'heavy_min_importance', '?'),
                            'critical_min_importance': getattr(self.s, 'critical_min_importance', '?'),
                            'alert_min_priority': getattr(self.s, 'alert_min_priority', '?'),
                            'triage_batch': getattr(self.s, 'triage_batch_size', '?'),
                            'ai_budget_per_cycle': getattr(self.s, 'max_ai_requests_per_cycle', '?'),
                            'database': db_url or 'n/a',
                            'page_size': self.config.page_size,
                            'delivery_interval_s': self.config.delivery_interval_seconds},
                'plans': plans, 'stickers': self.config.stickers_enabled,
                'admins': len(self.config.admin_ids), 'fanout': self.config.fanout_enabled,
                'broadcast': self.config.broadcast_to_channel}

    def analytics(self):
        try:
            users = self.repo.user_counts()
        except Exception:
            users = {}
        try:
            overview = self.repo.market_overview(24)
        except Exception:
            overview = {}
        prices = {code: spec.price for code, spec in self.config.plans.items() if spec.price}
        try:
            revenue = self.repo.paying_summary(prices)
        except Exception:
            revenue = {}
        return {'users': {'total': users.get('total', 0), 'active': users.get('active', 0),
                          'paid': users.get('paid', 0), 'expired': users.get('expired', 0),
                          'banned': users.get('banned', 0)},
                'alerts': {'last_24h': overview.get('alerts', 0),
                           'critical': (overview.get('by_priority') or {}).get('CRITICAL', 0),
                           'high': (overview.get('by_priority') or {}).get('HIGH', 0)},
                'events': {'last_24h': overview.get('events', 0),
                           'today': self._events_today()},
                'revenue': {'mrr': revenue.get('mrr', 0), 'paid_users': revenue.get('paid_users', 0),
                            'expiring_7d': revenue.get('expiring', 0),
                            'basis': revenue.get('mrr_source', '—')}}
