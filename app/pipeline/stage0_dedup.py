"""Event clustering after article deduplication, before importance filtering."""
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Optional
from .event_identity import (article_novelty, canonical_facts, material_changes, norm,
                             protected_status, select_match)

log = logging.getLogger(__name__)


class IdentityReviewRequired(RuntimeError):
    """No event is created when multiple existing incidents could match."""


@dataclass
class Stage0Result:
    decision: str
    news_id: int
    event: Any = None
    facts: Dict = field(default_factory=dict)
    changes: Dict = field(default_factory=dict)
    similarity: float = 0.0
    embedding: Optional[list] = None
    reason: str = ''
    novelty: str = 'NEW'

    @property
    def material(self):
        """What THIS article added to the event, model independent."""
        return material_changes(self.changes)


class Stage0:
    def __init__(self, settings, db, router):
        self.s, self.db, self.router = settings, db, router

    @staticmethod
    def _diff_state(facts, event):
        changes = {}
        for key, new in facts.get('state', {}).items():
            if key.startswith('_') or new in (None, '', []):
                continue
            old = (event.state or {}).get(key)
            if old is None or (new != old if type(new) in (int, float) else norm(new) != norm(old)):
                changes[key] = {'old': old, 'new': new}
        status = protected_status(event.status, facts.get('status', 'REPORTED'))
        if status != event.status:
            changes['status'] = {'old': event.status, 'new': status}
        if facts['event_type'] == 'SECURITY_INCIDENT' and event.event_type == 'PROTOCOL_UPGRADE':
            changes['event_type'] = {'old': event.event_type, 'new': facts['event_type']}
        old_claims = [norm(c) for c in event.key_claims or []]
        new_claims = []
        for claim in facts.get('key_claims', []):
            c = norm(claim)
            tokens = set(c.split())
            numbers = re.findall(r'\d+(?:\.\d+)?', claim)
            polarity = tokens & {'no', 'not', 'never', 'denied', 'rejected', 'approved'}
            redundant = False
            for old, original in zip(old_claims, event.key_claims or []):
                ot = set(old.split())
                similar = len(tokens & ot)/max(1, len(tokens | ot)) >= 0.80
                if c == old or (similar and numbers == re.findall(r'\d+(?:\.\d+)?', original) and
                                polarity == ot & {'no', 'not', 'never', 'denied', 'rejected', 'approved'}):
                    redundant = True
                    break
            if not redundant:
                new_claims.append(claim)
        if new_claims:
            changes['new_claims'] = new_claims
        return changes

    async def run_prepared(self, job, facts, embedding, candidates):
        facts = canonical_facts(facts)
        if job.assignment:
            d = job.assignment
            return Stage0Result(d['decision'], d['news_id'], self.db.get_event(d['event_id']),
                                facts, d['changes'], embedding=embedding, reason='checkpoint',
                                novelty=article_novelty(d['decision'], d['changes']))
        news = self.db.get_news(job.news_id)
        model = (job.embedding_cache or {}).get('model')
        matched, sim, reason = select_match(facts, candidates, embedding, model,
            news.published_at or news.fetched_at, self.s.event_identity_window_hours,
            self.s.similarity_threshold,
            getattr(self.s, 'event_identity_strong_window_hours', None))
        if reason.startswith('ambiguous'):
            message = 'identity_review_required: '+reason+'; inspect candidates with audit_events.py'
            # Persist actionable reason before the orchestrator's generic exception
            # handler. defer_job is a no-op once status has left processing.
            self.db.defer_job(job.id, message, self.s)
            log.warning('news_id=%s %s', job.news_id, message)
            raise IdentityReviewRequired(message)
        changes = self._diff_state(facts, matched) if matched else {}
        if matched:
            facts['status'] = protected_status(matched.status, facts['status'])
        d = self.db.assign_batch_event(job.id, facts, embedding,
                                      matched.id if matched else None, changes)
        ev = self.db.get_event(d['event_id'])
        ev._embedding_model_key = model
        ev._first_published_at = (ev.state or {}).get('_identity_first_published_at') or ev.created_at
        ev._last_published_at = news.published_at or news.fetched_at
        candidates[:] = [e for e in candidates if e.id != ev.id]
        candidates.insert(0, ev)
        del candidates[self.s.max_event_candidates:]
        log.info('news_id=%s event_id=%s decision=%s novelty=%s why=%s', job.news_id, ev.id,
                 d['decision'], article_novelty(d['decision'], d['changes']), reason)
        return Stage0Result(d['decision'], d['news_id'], ev, facts, d['changes'], sim, embedding,
                            reason, article_novelty(d['decision'], d['changes']))

    async def run(self, raw):
        raise RuntimeError('Use Pipeline.process/process_pending with batch facts and embeddings')
