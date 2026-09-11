"""Per-user alert delivery.

The pipeline flow is untouched:

    Event -> Analysis -> Alert Policy -> AlertOutbox -> Telegram

`AlertOutbox` remains the only place alerts are generated, and the channel send
still decides the outbox result, so retries keep working exactly as before. This
module adds a SECOND, independent stage: durable fan-out to subscribers, stored
in `bot_alert_deliveries` and retried by its own worker. A fan-out failure can
never mark an outbox row as failed, and can never block the pipeline.
"""
import asyncio
import logging
from datetime import datetime

from . import formatters as fmt
from . import keyboards as kb
from . import logbus, stickers, subscription
from .security import safe_error

log = logging.getLogger(__name__)

WATCH_PREFIX = '🔔 <b>Watchlist Alert</b>'
DELAY_NOTE = '⏳ <i>Delayed delivery (FREE plan). Upgrade for real-time alerts.</i>'


class AlertDelivery:
    def __init__(self, bot):
        self.bot = bot
        self._task = None

    # -------------------------------------------------------------- helpers
    @property
    def repo(self):
        return self.bot.repo

    @property
    def config(self):
        return self.bot.config

    def _chat_of(self, user):
        return user.get('chat_id') or user.get('telegram_user_id')

    # -------------------------------------------------------------- fan-out
    def enqueue_broadcast(self, text, meta, *, outbox_id=None):
        """Queue one delivery row per eligible user. Returns the number queued."""
        if not self.config.fanout_enabled:
            return 0
        meta = meta or {}
        now = datetime.utcnow()
        haystack = ' '.join(str(meta.get(key) or '') for key in ('title', 'verdict')).lower()
        try:
            watchers = self.repo.watch_matches(assets=meta.get('assets') or (),
                                               event_id=meta.get('event_id'), text=haystack)
        except Exception as exc:
            watchers = {}
            log.warning('Watchlist matching skipped: %s', type(exc).__name__)
        queued, hit_ids = 0, []
        slot = stickers.choose_slot(meta) or ''
        for user in self.repo.iter_alertable_users():
            try:
                watch_ids = watchers.get(user['id']) or []
                routing = subscription.route_alert(user, meta, self.config, now=now,
                                                   sent_today=self.repo.sent_today(user['id'], now),
                                                   watch_hit=False)
                if not routing.deliver and watch_ids:
                    routing = subscription.route_alert(user, meta, self.config, now=now,
                                                       sent_today=self.repo.sent_today(user['id'], now),
                                                       watch_hit=True)
                if not routing.deliver:
                    continue
                delivery_id = self.repo.enqueue_delivery(
                    user_id=user['id'], text=text, priority=meta.get('priority', 'NORMAL'),
                    kind=routing.kind, analysis_id=meta.get('analysis_id'),
                    event_id=meta.get('event_id'), outbox_id=outbox_id,
                    due_at=subscription.due_at(now, routing.delay_minutes), sticker_slot=slot)
                if delivery_id:
                    queued += 1
                    if routing.kind == subscription.KIND_WATCHLIST:
                        hit_ids.extend(watch_ids)
            except Exception as exc:
                log.warning('Fan-out skipped for one user: %s', type(exc).__name__)
        if hit_ids:
            try:
                self.repo.bump_watch(hit_ids)
            except Exception:
                pass
        if queued:
            log.info('Alert fan-out queued for %d user(s) (event %s, priority %s)',
                     queued, meta.get('event_id'), meta.get('priority'))
        return queued

    # -------------------------------------------------------------- sending
    def _compose(self, delivery, user, plan):
        parts = []
        if delivery.get('kind') == subscription.KIND_WATCHLIST:
            parts.append(WATCH_PREFIX)
        parts.append(delivery.get('text') or '')
        if plan.delay_minutes and not plan.has('realtime'):
            parts.append(DELAY_NOTE)
        text = '\n'.join(p for p in parts if p)
        if fmt.units(text) > 4000:
            text, _ = fmt.shorten_for_telegram(text, 3900)
        return text

    async def _send_one(self, delivery, user):
        plan = subscription.effective_plan(user, self.config)
        chat_id = self._chat_of(user)
        if not chat_id:
            self.repo.finish_delivery(delivery['id'], False, error='no chat id',
                                      max_attempts=1)
            return False
        sticker_id = self.config.sticker(delivery.get('sticker_slot')) if delivery.get('sticker_slot') else None
        if sticker_id:
            await self.bot.send_sticker(chat_id, sticker_id)      # best effort, never fatal
        markup = kb.markup(kb.alert_message(delivery.get('event_id'), plan,
                                            has_event=bool(delivery.get('event_id'))))
        return await self.bot.send_html(chat_id, self._compose(delivery, user, plan),
                                        reply_markup=markup)

    async def flush(self, limit=None):
        """Send every due delivery. Returns (sent, failed)."""
        limit = limit or self.config.delivery_batch
        try:
            rows = self.repo.due_deliveries(limit)
        except Exception as exc:
            log.warning('Delivery queue unreadable: %s', type(exc).__name__)
            return 0, 0
        sent = failed = 0
        for delivery, user in rows:
            try:
                ok = await self._send_one(delivery, user)
                if ok is True:
                    self.repo.finish_delivery(delivery['id'], True)
                    sent += 1
                elif ok == 'unreachable':
                    self.repo.set_status(user['id'], 'BLOCKED')
                    self.repo.drop_deliveries(user['id'])
                    self.repo.finish_delivery(delivery['id'], False, error='user unreachable',
                                              max_attempts=1)
                    failed += 1
                else:
                    self.repo.finish_delivery(delivery['id'], False, error='send failed',
                                              max_attempts=self.config.delivery_max_attempts)
                    failed += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                failed += 1
                try:
                    self.repo.finish_delivery(delivery['id'], False,
                                              error=safe_error(exc, self.config.secrets),
                                              max_attempts=self.config.delivery_max_attempts)
                except Exception:
                    pass
                log.warning('Delivery %s deferred: %s', delivery.get('id'), type(exc).__name__)
        return sent, failed

    # ------------------------------------------------------------- worker
    async def run_worker(self):
        """Background loop: deliveries + log persistence. Never dies on error."""
        interval = self.config.delivery_interval_seconds
        while True:
            try:
                await self.flush()
                logbus.flush_to_repo(self.bot.log_handler, self.repo,
                                     max_rows=self.config.log_max_rows)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning('Delivery worker cycle failed: %s', type(exc).__name__)
            await asyncio.sleep(interval)

    def start(self):
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self.run_worker(), name='bot-delivery')
        return self._task

    async def stop(self):
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
