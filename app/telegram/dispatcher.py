"""Fan-out + push delivery for real-time and critical alerts.

Two independent, idempotent phases:

  fanout()  -> reads events the access policy has just (re)scored, decides which
               users are eligible, and writes ONE durable delivery row per user
               per material version of the event.
  deliver() -> sends due rows through an injected async sender and records the
               outcome with backoff.

Because the delivery row carries the anti-spam fingerprint under a UNIQUE
constraint, replaying either phase after a crash cannot double-send.
The sender is injected, so this module never imports python-telegram-bot.
"""
from __future__ import annotations

import asyncio
import logging
import os

from . import access_policy, antispam, keyboards, stickers, views
from .plans import PLAN_NORMAL, PLAN_PRO, normalize_plan

log = logging.getLogger(__name__)

# Only genuinely important events are pushed into a Telegram chat. This is a
# DELIVERY floor on the priority the existing Alert Policy already assigned; no
# new score is computed here, classification is untouched, and an ordinary event
# is still stored and still readable in 📰 News - it simply is not pushed.
PROACTIVE_MIN_PRIORITY = 'HIGH'


def _proactive_floor(settings) -> str:
    """BOT_PROACTIVE_MIN_PRIORITY, defaulting to HIGH. Existing ladder, no new scale."""
    raw = getattr(settings, 'bot_proactive_min_priority', '') or \
        os.getenv('BOT_PROACTIVE_MIN_PRIORITY', '')
    floor = access_policy.normalize_priority(raw)
    if floor == access_policy.PRIORITY_NONE:
        floor = PROACTIVE_MIN_PRIORITY
    return floor


class AlertDispatcher:
    def __init__(self, settings, db, sender, thresholds=None):
        self.s = settings
        self.db = db
        self.sender = sender
        self.thresholds = thresholds or access_policy.AccessThresholds.from_settings(settings)
        self.interval = max(5, int(getattr(settings, 'bot_dispatch_interval_seconds', 20)))
        self.batch = max(1, int(getattr(settings, 'bot_dispatch_batch', 25)))
        self.max_attempts = max(1, int(getattr(settings, 'bot_delivery_max_attempts', 8)))
        self.proactive_min_priority = _proactive_floor(settings)

    # ------------------------------------------------------- proactive filter
    def is_proactive_worthy(self, access) -> bool:
        """Does this event deserve an unsolicited Telegram message at all?

        Reads only what the pipeline already decided:
          * a critical event always qualifies and keeps following the existing
            critical / recipient rules in access_policy,
          * otherwise the Alert Policy priority must reach the delivery floor.
        Everything below that is ordinary news: stored, browsable, never pushed.
        """
        if getattr(access, 'is_critical', False):
            return True
        return (access_policy.priority_rank(access.alert_priority)
                >= access_policy.priority_rank(self.proactive_min_priority))

    # ------------------------------------------------------------- fan-out
    def _eligible_plans(self):
        plans = {PLAN_PRO}
        if PLAN_NORMAL in access_policy.critical_recipient_plans(self.thresholds):
            plans.add(PLAN_NORMAL)
        return sorted(plans)

    @staticmethod
    def _matches(user, detail):
        """Custom Filters restrict; the Watchlist can always let an event through."""
        assets = {str(a).upper() for a in (user.get('assets') or [])}
        kinds = {str(t).upper() for t in (user.get('event_types') or [])}
        event_assets = {str(a).upper() for a in (detail.get('assets_list') or [])}
        event_type = str(detail.get('event_type') or '').upper()
        watched = False
        for kind, value in user.get('watch') or []:
            value = str(value).upper()
            if kind == 'ASSET' and value in event_assets:
                watched = True
            elif kind == 'EVENT' and value == str(detail.get('event_id')):
                watched = True
            elif kind == 'TYPE' and value == event_type:
                watched = True
            elif kind in {'PROJECT', 'INSTITUTION', 'SOURCE'} and value and (
                    value in str(detail.get('entity') or '').upper()
                    or value in str(detail.get('title') or '').upper()):
                watched = True
        if watched:
            return True
        if assets and not (assets & event_assets):
            return False
        if kinds and event_type not in kinds:
            return False
        return True

    def fanout(self) -> int:
        """Queue deliveries for every event the policy scored since last run."""
        queued = 0
        for row in self.db.pending_access_fanout(limit=self.batch):
            event_id = row['event_id']
            access = access_policy.classify(
                importance=row['importance'], alert_priority=row['alert_priority'],
                is_critical=row['is_critical'], price_impact=row['price_impact'],
                novelty=row['novelty'], thresholds=self.thresholds)
            if not self.is_proactive_worthy(access):
                # Ordinary news: stored by the pipeline, shown in News, not pushed.
                log.debug('no proactive push for event %s: priority=%s floor=%s',
                          event_id, access.alert_priority, self.proactive_min_priority)
                self.db.mark_fanout(event_id, 'done')
                continue
            detail = self.db.event_detail(event_id) or {}
            for user in self.db.recipients_for_dispatch(self._eligible_plans()):
                plan = normalize_plan(user['plan'])
                if not access_policy.should_push(plan, access, self.thresholds,
                                                user_min_priority=user.get('min_priority'),
                                                realtime_enabled=user.get('realtime_enabled', True)):
                    continue
                if plan == PLAN_PRO and not self._matches(user, detail):
                    continue
                previous = self.db.last_delivery(user['id'], event_id)
                decision = antispam.decide(previous, access.alert_priority, row['fingerprint'],
                                           is_critical=access.is_critical)
                if not decision.send:
                    continue
                created = self.db.enqueue_delivery(
                    user['id'], event_id, row['fingerprint'], priority=access.alert_priority,
                    kind=decision.kind, analysis_id=row.get('analysis_id'))
                if created:
                    queued += 1
            self.db.mark_fanout(event_id, 'done')
        return queued

    # ------------------------------------------------------------ delivery
    def _render(self, delivery, detail):
        plan = normalize_plan(delivery['plan'])
        priority = access_policy.normalize_priority(delivery['priority'])
        if priority == access_policy.PRIORITY_CRITICAL or detail.get('is_critical'):
            text = views.critical_alert(detail, plan)
        else:
            prefix = {'UPDATE': '🔄 <b>EVENT UPDATE</b>',
                      'ESCALATION': '⬆️ <b>PRIORITY UPGRADED</b>'}.get(delivery['kind'], '')
            body = views.event_card(detail if plan == PLAN_PRO else
                                    {k: detail.get(k) for k in
                                     ('event_id', 'title', 'event_type', 'importance',
                                      'alert_priority', 'novelty', 'created_at', 'article_count',
                                      'source_count', 'has_analysis')}, plan)
            text = (prefix+'\n'+body) if prefix else body
        keyboard = keyboards.event_actions(detail.get('event_id'), plan,
                                          has_sources=bool(detail.get('sources')))
        sticker = stickers.sticker_for(priority, detail.get('event_type'), self.s,
                                      user_enabled=delivery.get('stickers_enabled', True))
        return text, keyboard, sticker

    async def deliver(self) -> int:
        sent = 0
        for delivery in self.db.due_deliveries(limit=self.batch):
            detail = self.db.event_detail(delivery['event_id'])
            if detail is None:
                self.db.suppress_delivery(delivery['id'], 'event disappeared')
                continue
            # Final server-side check: a subscription may have lapsed between
            # fan-out and delivery, so authorization is re-derived here too.
            access = access_policy.classify(
                importance=detail.get('importance'), alert_priority=delivery['priority'],
                is_critical=detail.get('is_critical'), price_impact=detail.get('price_impact'),
                novelty=detail.get('novelty'), thresholds=self.thresholds)
            if not access_policy.should_push(delivery['plan'], access, self.thresholds):
                self.db.suppress_delivery(delivery['id'], 'no longer eligible at delivery time')
                continue
            if not self.is_proactive_worthy(access):
                self.db.suppress_delivery(delivery['id'],
                                          'ordinary news: below the proactive push floor')
                continue
            text, keyboard, sticker = self._render(delivery, detail)
            try:
                ok = await self.sender(delivery['chat_id'], text, keyboard, sticker)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.db.finish_delivery(delivery['id'], False, type(exc).__name__, self.max_attempts)
                continue
            self.db.finish_delivery(delivery['id'], bool(ok),
                                   '' if ok else 'delivery not confirmed', self.max_attempts)
            sent += 1 if ok else 0
        return sent

    async def pump(self) -> dict:
        queued = 0
        try:
            queued = self.fanout()
        except Exception as exc:
            log.warning('alert fan-out deferred: %s', type(exc).__name__)
        sent = await self.deliver()
        if queued or sent:
            log.info('Bot alerts: queued=%d sent=%d', queued, sent)
        return {'queued': queued, 'sent': sent}

    async def run(self):
        while True:
            try:
                await self.pump()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception('dispatcher cycle failed: %s', type(exc).__name__)
            await asyncio.sleep(self.interval)
