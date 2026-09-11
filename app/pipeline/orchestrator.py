"""Durable batch pipeline: articles -> incident evidence -> event analysis."""
import asyncio
import hashlib
import json
import logging
from collections import defaultdict
from datetime import datetime
from ..sources.base import RawNews
from ..sources.prefilter import Prefilter
from ..telegram.formatter import format_alert
from ..providers.base import BudgetExceeded
from .batch_triage import BatchTriage
from .stage0_dedup import Stage0
from .stage_heavy import HeavyAnalysis
from .impact_policy import HEAVY_SYSTEM, POLICY_VERSION, source_coverage, price_rows
from . import alert_policy
from .event_identity import utc

log = logging.getLogger(__name__)
NOVELTY_ORDER = ['DUPLICATE', 'INCREMENTAL', 'NEW']


def evidence_action(decision, has_analysis, importance, threshold,
                    event_type=None, critical_types=(), critical_threshold=None):
    """A lower-scored second source still belongs to the incident evidence.

    Critical event classes (hacks, regulation, ETF decisions) reach analysis on a
    lower importance floor: silence there is more expensive than an extra call.
    """
    if decision == 'DUPLICATE' and has_analysis:
        return 'EVIDENCE_ONLY'
    if importance >= threshold:
        return 'ANALYZE'
    if event_type and event_type in (critical_types or ()):
        floor = threshold if critical_threshold is None else critical_threshold
        if importance >= floor:
            return 'ANALYZE'
    return 'EVIDENCE_ONLY'


def cache_signature(event, articles):
    payload = {'policy': POLICY_VERSION, 'event': event, 'articles': articles}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str,
                                    ensure_ascii=False).encode()).hexdigest()


def event_novelty(model_novelty, article_novelties):
    """Novelty of the event update, decided on identity first.

    The model may still tell us the market already knows; it does not get to
    decide whether this article is new information about the event.
    """
    if model_novelty in {'STALE', 'ALREADY_PRICED'}:
        return model_novelty
    known = [n for n in article_novelties if n in NOVELTY_ORDER]
    return max(known, key=NOVELTY_ORDER.index) if known else (model_novelty or 'NEW')


class Pipeline:
    def __init__(self, settings, db, router, bot, prices):
        self.s, self.db, self.router, self.bot, self.prices = settings, db, router, bot, prices
        self.prefilter = Prefilter(settings)
        self.triage = BatchTriage(settings, router)
        self.stage0 = Stage0(settings, db, router)
        self.heavy = HeavyAnalysis(settings, router)
        self._lock = asyncio.Lock()

    def enqueue(self, raw):
        result = self.prefilter.check(raw)
        return self.db.enqueue_news(raw, result.keep, result.reason)

    async def process(self, raw):
        self.enqueue(raw)
        await self.process_pending()

    async def flush_alerts(self):
        for row in self.db.due_alerts():
            try:
                sent = await self.bot.send_alert(row.text)
                self.db.finish_alert(row.id, sent is True, '' if sent is True else 'Telegram delivery not confirmed')
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.db.finish_alert(row.id, False, type(exc).__name__)

    async def process_pending(self):
        async with self._lock:
            pairs = self.db.claim_batch_jobs(self.s.max_jobs_per_cycle)
            try:
                await self._process(pairs)
            except BudgetExceeded:
                log.info('AI budget reached; unfinished work deferred without retry penalty')
            finally:
                for job, news in pairs:
                    self.db.defer_job(job.id, 'cycle interrupted or budget reached', self.s, penalize=False)

    async def _process(self, pairs):
        active = []
        now = datetime.utcnow()
        for job, news in pairs:
            stamp = utc(news.published_at or news.fetched_at)
            if not job.assignment and (now-stamp).total_seconds() > self.s.max_news_age_hours*3600:
                self.db.finish_job(job.id, 'queue_stale')
            else:
                active.append((job, news))
        fresh = [(j, n) for j, n in active if not j.triage]
        for chunk in self.triage.chunks(fresh):
            try:
                result = await self.triage.run(chunk, on_valid=lambda i, item: self.db.checkpoint_job(i, triage=item))
                for job, news, record in chunk:
                    if str(job.id) in result.errors:
                        self.db.defer_job(job.id, result.errors[str(job.id)], self.s)
            except BudgetExceeded:
                raise
            except Exception as exc:
                for job, news, record in chunk:
                    self.db.defer_job(job.id, 'triage '+type(exc).__name__, self.s)
        eligible = []
        for old, news in active:
            job = self.db.batch_job(old.id)
            if job.status != 'processing' or not job.triage:
                continue
            if job.triage['decision'] == 'REMOVE':
                self.db.finish_job(job.id, 'batch_triage')
            else:
                # Importance gates Heavy AFTER evidence has joined the incident.
                eligible.append((job, news))
        model = self.s.embed_model+':'+str(self.s.embed_dim)
        missing = [(j, n) for j, n in eligible if not j.assignment and
                   (not j.embedding_cache or j.embedding_cache.get('model') != model)]
        for offset in range(0, len(missing), self.s.embedding_batch_size):
            group = missing[offset:offset+self.s.embedding_batch_size]
            try:
                vectors = await self.router.embed_many([n.title+'\n'+n.content[:1500] for j, n in group])
                if len(vectors) != len(group):
                    raise ValueError('embedding result count')
                for (j, n), vector in zip(group, vectors):
                    self.db.checkpoint_job(j.id, embedding_cache={'model': model, 'vector': vector})
            except BudgetExceeded:
                raise
            except Exception as exc:
                for j, n in group:
                    self.db.defer_job(j.id, 'embedding '+type(exc).__name__, self.s)
        candidates = self.db.candidate_events(self.s.search_window_days, self.s.max_event_candidates, model)
        groups = defaultdict(list)
        eligible.sort(key=lambda x: (utc(x[1].published_at or x[1].fetched_at), x[0].id))
        for old, news in eligible:
            job = self.db.batch_job(old.id)
            if job.status != 'processing':
                continue
            try:
                vector = (job.embedding_cache or {}).get('vector', [])
                s0 = await self.stage0.run_prepared(job, job.triage['facts'], vector, candidates)
                # Do not finish low importance yet: a later source in this SAME
                # cycle may make the aggregate event material.
                groups[s0.event.id].append((self.db.batch_job(job.id), news, s0))
            except BudgetExceeded:
                raise
            except Exception as exc:
                self.db.defer_job(job.id, 'assignment '+type(exc).__name__, self.s)
        ranked = sorted(groups.items(), key=lambda x: self.db.get_event(x[0]).importance or 0, reverse=True)
        for event_id, group in ranked:
            event = self.db.get_event(event_id)
            has_analysis = self.db.event_has_analysis(event_id)
            decision = 'NEW' if any(s.decision == 'NEW' for j, n, s in group) else (
                'UPDATE' if any(s.decision == 'UPDATE' for j, n, s in group) else 'DUPLICATE')
            if evidence_action(decision, has_analysis, event.importance or 0, self.s.heavy_min_importance,
                               event.event_type, self.s.critical_event_types,
                               getattr(self.s, 'critical_min_importance', None)) != 'ANALYZE':
                for job, news, s0 in group:
                    self.db.complete_evidence(job.id)
                # Evidence-only events carry no alert decision. That IS the answer:
                # the Alert Policy did not consider them important, so they are the
                # low-importance news a NORMAL bot user may browse. Publishing them
                # to the access index is what keeps the paywall out of the articles.
                self._project_access(event, group)
                continue
            try:
                await self._analyze_event(event_id, group)
            except BudgetExceeded:
                raise
            except Exception as exc:
                log.warning('Event analysis deferred: %s', type(exc).__name__)
                for job, news, s0 in group:
                    self.db.defer_job(job.id, 'heavy '+type(exc).__name__, self.s)
        log.info('Evidence funnel: input=%d kept=%d event_groups=%d queue=%s',
                 len(active), len(eligible), len(groups), self.db.batch_stats())

    def _alert_decision(self, event, group, heavy, triage):
        """Importance, price impact and novelty are weighed separately here."""
        novelty = event_novelty(heavy.get('novelty'), [s.novelty for j, n, s in group])
        material = sorted({k for j, n, s in group for k in s.material})
        importance = max(float(heavy.get('event_importance') or 0),
                         float(event.importance or 0), float(triage.get('importance') or 0))
        last_alert = None
        if hasattr(self.db, 'event_alert_state'):
            last_alert = self.db.event_alert_state(event.id)
        return alert_policy.decide(
            heavy, event.event_type, importance, novelty=novelty,
            is_new_event=any(s.decision == 'NEW' for j, n, s in group),
            material_changes=material, last_alert=last_alert,
            min_priority=getattr(self.s, 'alert_min_priority', 'NORMAL'),
            critical_types=self.s.critical_event_types)

    async def _analyze_event(self, event_id, group):
        leader, news, s0 = group[-1]
        event = self.db.get_event(event_id)
        triage = dict(leader.triage, importance=event.importance or 0)
        self.db.checkpoint_job(leader.id, triage=triage)
        articles = self.db.event_articles(event_id, limit=8)
        event_dump = {'id': event.id, 'type': event.event_type, 'title': event.title,
                      'entity': event.entity, 'action': event.action, 'target': event.target,
                      'status': event.status, 'assets': event.assets,
                      # Private bookkeeping (alert history, identity stamps) never
                      # enters the prompt or the heavy cache signature.
                      'state': {k: v for k, v in (event.state or {}).items()
                                if not k.startswith('_alert')},
                      'key_claims': event.key_claims, 'sources': event.sources,
                      'article_count': event.article_count, 'first_seen': event.created_at}
        coverage = source_coverage(articles, event.article_count)
        signature = cache_signature(event_dump, articles)
        cache = leader.heavy_cache
        if cache and cache.get('signature') == signature and cache.get('result', {}).get('policy_version') == POLICY_VERSION:
            heavy = cache['result']
        else:
            snapshots = {}
            for asset in list(dict.fromkeys(event.assets or []))[:7]:
                snap = await self.prices.snapshot(asset)
                if snap:
                    snapshots[asset] = snap
            history = [{'at': u.created_at, 'changes': u.changes} for u in self.db.event_updates(event_id, 5)]
            # What THIS batch added is stated explicitly: novelty is not guesswork.
            new_evidence = {'article_novelty': [s.novelty for j, n, s in group],
                            'material_changes': sorted({k for j, n, s in group for k in s.material})}
            context = HeavyAnalysis.build_context(json.dumps(articles, ensure_ascii=False),
                event_dump, history, [new_evidence], json.dumps(snapshots),
                {'importance': triage['importance'], 'reason': triage['reason']})
            # Keep valid JSON and report exactly which evidence entered the prompt.
            prompt_limit = self.s.batch_max_input_bytes-len(HEAVY_SYSTEM.encode())-300
            while len(context.encode()) > prompt_limit and len(articles) > 1:
                articles = articles[1:]
                context = HeavyAnalysis.build_context(json.dumps(articles, ensure_ascii=False),
                    event_dump, [], [new_evidence], json.dumps(snapshots), {'importance': triage['importance']})
            if len(context.encode()) > prompt_limit:
                raise ValueError('Heavy context exceeds configured input budget')
            coverage = source_coverage(articles, event.article_count)
            heavy, results = await self.heavy.run(context, event_dump, articles, coverage)
            self.db.add_votes([{'news_id': news.id, 'event_id': event_id, 'stage': 'heavy',
                'model_name': r.spec.name, 'ok': r.ok, 'output': r.data if r.ok else None,
                'error': r.error, 'latency_ms': r.latency_ms} for r in results])
            if heavy.get('fallback_exhausted'):
                raise RuntimeError('all Heavy providers failed')
            for job, n, result in group:
                self.db.checkpoint_job(job.id, heavy_cache={'signature': signature, 'result': heavy})
        # Alert policy: importance, event class, novelty and price impact together.
        # An empty asset list or LOW price impact no longer silences the event.
        alert = self._alert_decision(event, group, heavy, triage)
        heavy = dict(heavy, alert=alert.as_dict())
        text = None
        if alert.send:
            dedup = 'NEW' if any(s.decision == 'NEW' for j, n, s in group) else 'UPDATE'
            raw = RawNews(news.source, news.url, news.title, news.content, news.published_at)
            text = format_alert(raw, event, dedup, 'heavy', heavy, None, heavy, triage, alert=alert.as_dict())
        log.info('Event #%s alert=%s priority=%s score=%.2f novelty=%s impact=%s importance=%.1f',
                 event_id, alert.send, alert.priority, alert.score,
                 alert.breakdown.get('novelty'), alert.breakdown.get('price_impact'),
                 alert.breakdown.get('importance', 0))
        # Unavailable is not zero: no Prediction rows or numerical outcomes fabricated.
        analysis_id = self.db.finalize_batch_event([j.id for j, n, s in group], leader.id,
                                                  heavy, price_rows(heavy), text)
        if alert.send and hasattr(self.db, 'mark_event_alert'):
            self.db.mark_event_alert(event_id, alert.as_dict())
        # Real pipeline output -> user access tier. No manual per-article flag.
        self._project_access(event, group, heavy=heavy, alert=alert.as_dict(),
                             analysis_id=analysis_id)
        return analysis_id

    def _project_access(self, event, group, heavy=None, alert=None, analysis_id=None):
        """Additive bot hook: recompute the User Access Tier for this event.

        Best effort by design. The bot subsystem is downstream of the pipeline and
        must never be able to fail an analysis, so every error is logged and
        swallowed; the repository backfill picks the event up later.
        """
        project = getattr(self.db, 'project_event_access', None)
        if project is None:
            return None
        try:
            material = sorted({k for j, n, s in group for k in s.material})
            return project(event_id=event.id, analysis_id=analysis_id, heavy=heavy or {},
                           alert=alert or {}, material_changes=material, settings=self.s,
                           event_importance=float(event.importance or 0))
        except Exception as exc:
            log.warning('Bot access projection skipped for event #%s: %s',
                        event.id, type(exc).__name__)
            return None
