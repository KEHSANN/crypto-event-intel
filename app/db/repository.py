"""Evidence-aware repository; inherits unchanged persistence APIs from snapshot.

No destructive migration, no historical event merge, no rewritten predictions.
Keep repository_base.py alongside this file. Single worker process is required.
"""
import copy
from datetime import timedelta
from urllib.parse import urlsplit
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from .repository_base import Database as BaseDatabase
from .models import NewsItem, BatchJob, Event, EventUpdate, EventVector, Analysis, utcnow
from ..pipeline.event_identity import article_identity, clean_url, canonical_facts, protected_status, norm
from ..utils.text import exact_hash, normalized_hash


class Database(BaseDatabase):
    def enqueue_news(self, raw, keep=True, reason=''):
        eh, nh = exact_hash(raw.title, raw.content), normalized_hash(raw.title, raw.content)
        url = clean_url(raw.url)[:1024]
        identity = article_identity(raw.source, url, raw.title, raw.content)
        try:
            with self.session() as s:
                if s.scalar(select(BatchJob.id).where(BatchJob.content_hash == identity)) is not None:
                    return None
                # Legacy hashes were global; compatibility check is source/URL scoped.
                prior = s.scalar(select(NewsItem.id).where(
                    NewsItem.source == raw.source[:64], NewsItem.url == url,
                    (NewsItem.exact_hash == eh) | (NewsItem.normalized_hash == nh)))
                if prior is not None:
                    return None
                n = NewsItem(source=raw.source[:64], url=url, title=raw.title,
                    content=raw.content, published_at=raw.published_at, exact_hash=eh,
                    normalized_hash=nh, pipeline_status='queued' if keep else 'dropped',
                    dropped_at_stage='' if keep else 'prefilter')
                s.add(n)
                s.flush()
                j = BatchJob(news_id=n.id, content_hash=identity,
                             status='pending' if keep else 'filtered', last_error=reason)
                s.add(j)
                s.flush()
                return j.id
        except IntegrityError:
            with self.session() as s:
                if s.scalar(select(BatchJob.id).where(BatchJob.content_hash == identity)) is not None:
                    return None
            raise

    def get_news(self, news_id):
        with self.session() as s:
            return s.get(NewsItem, news_id)

    def candidate_events(self, days, limit, model_key=None):
        # Model provenance gates vector comparison, not candidate retrieval.
        with self.session() as s:
            rows = list(s.scalars(select(Event).where(Event.updated_at >= utcnow()-timedelta(days=days))
                .order_by(Event.updated_at.desc(), Event.id.desc()).limit(limit)))
            ids = [e.id for e in rows]
            if not ids:
                return []
            provenance = dict(s.execute(select(EventVector.event_id, EventVector.model_key)
                .where(EventVector.event_id.in_(ids))).all())
            spans = {row[0]: (row[1], row[2]) for row in s.execute(select(
                NewsItem.event_id,
                func.min(func.coalesce(NewsItem.published_at, NewsItem.fetched_at)),
                func.max(func.coalesce(NewsItem.published_at, NewsItem.fetched_at)))
                .where(NewsItem.event_id.in_(ids)).group_by(NewsItem.event_id)).all()}
            for e in rows:
                e._embedding_model_key = provenance.get(e.id)
                first, last = spans.get(e.id, (None, None))
                e._first_published_at = first
                # Identity may extend past the first article only while the
                # incident keeps receiving coverage; the newest one bounds it.
                e._last_published_at = last
            return rows

    def event_alert_state(self, event_id):
        """Last alert emitted for this event, so follow-ups only escalate."""
        with self.session() as s:
            e = s.get(Event, event_id)
            return copy.deepcopy((e.state or {}).get('_alert')) if e else None

    def mark_event_alert(self, event_id, payload):
        with self.session() as s:
            e = s.get(Event, event_id)
            if e is None:
                return None
            state = copy.deepcopy(e.state or {})
            history = list(state.get('_alert_history') or [])
            history.append({'at': utcnow().isoformat(), 'priority': payload.get('priority'),
                            'score': payload.get('score')})
            state['_alert'] = copy.deepcopy(payload)
            state['_alert_history'] = history[-20:]
            e.state = state
            e.updated_at = utcnow()
            return payload.get('priority')

    def event_has_analysis(self, event_id):
        with self.session() as s:
            return s.scalar(select(Analysis.id).where(Analysis.event_id == event_id).limit(1)) is not None

    def complete_evidence(self, job_id):
        with self.session() as s:
            j = s.get(BatchJob, job_id)
            if j.status == 'done':
                return
            j.status, j.updated_at = 'done', utcnow()
            n = s.get(NewsItem, j.news_id)
            n.pipeline_status, n.dropped_at_stage = 'evidence_only', ''

    def event_articles(self, event_id, limit=8):
        # Bounded, publisher-diverse context across cycles, including corroboration.
        with self.session() as s:
            rows = s.execute(select(NewsItem, BatchJob).join(BatchJob, BatchJob.news_id == NewsItem.id, isouter=True)
                .where(NewsItem.event_id == event_id)
                .order_by(NewsItem.id.desc()).limit(200)).all()
            selected, leftovers, publishers = [], [], set()
            for n, j in rows:
                publisher = (urlsplit(n.url).hostname or norm(n.source)).removeprefix('www.')
                row = {'id': n.id, 'source': n.source, 'url': n.url, 'title': n.title[:300],
                       'content': n.content[:2400],
                       'published_at': n.published_at.isoformat() if n.published_at else None,
                       'facts': (j.triage or {}).get('facts', {}) if j else {}}
                if publisher not in publishers and len(selected) < limit:
                    selected.append(row)
                    publishers.add(publisher)
                else:
                    leftovers.append(row)
            return sorted((selected+leftovers[:max(0, limit-len(selected))])[:limit], key=lambda a: a['id'])

    def assign_batch_event(self, job_id, facts, vector, matched_id=None, changes=None):
        f = canonical_facts(facts)
        changes = copy.deepcopy(changes or {})
        with self.session() as s:
            job = s.get(BatchJob, job_id)
            if job.assignment:
                return dict(job.assignment)
            news = s.get(NewsItem, job.news_id)
            e = s.get(Event, matched_id) if matched_id else None
            if matched_id and e is None:
                raise ValueError('matched event no longer exists')
            if e is None:
                state = dict(f['state'])
                state['_identity_first_published_at'] = (news.published_at or news.fetched_at).isoformat()
                e = Event(title=f.get('summary') or news.title, event_type=f['event_type'],
                    entity=f['entity'], assets=f['assets'], action=f['action'], target=f['target'],
                    status=f['status'], state=state, key_claims=f['key_claims'],
                    embedding=vector, sources=[news.source], article_count=0)
                s.add(e)
                s.flush()
                decision = 'NEW'
            else:
                decision = 'UPDATE' if changes else 'DUPLICATE'
                state = copy.deepcopy(e.state or {})
                conflicts = list(state.get('_conflicts') or [])
                for k, v in f['state'].items():
                    if k.startswith('_') or v in (None, '', []):
                        continue
                    old = state.get(k)
                    if old in (None, '', []):
                        state[k] = v
                    elif old != v:
                        # Preserve both reported values instead of silently overwriting.
                        conflict = {'field': k, 'old': old, 'reported': v, 'news_id': news.id}
                        if conflict not in conflicts:
                            conflicts.append(conflict)
                if conflicts:
                    state['_conflicts'] = conflicts[-30:]
                if '_identity_first_published_at' not in state:
                    first = s.scalar(select(func.min(func.coalesce(NewsItem.published_at, NewsItem.fetched_at)))
                        .where(NewsItem.event_id == e.id))
                    state['_identity_first_published_at'] = (first or e.created_at).isoformat()
                e.state = state
                e.key_claims = list(dict.fromkeys((e.key_claims or [])+f['key_claims']))[-30:]
                e.status = protected_status(e.status, f['status'])
                e.assets = list(dict.fromkeys((e.assets or [])+f['assets']))[:8]
                if f['event_type'] == 'SECURITY_INCIDENT':
                    e.event_type = f['event_type']
                if changes:
                    e.update_count = (e.update_count or 0)+1
                    s.add(EventUpdate(event_id=e.id, news_id=news.id, changes=changes))
            news.event_id, news.dedup_result, news.embedding = e.id, decision, vector
            s.flush()
            # Transactional recount, including retries: no article-count inflation.
            e.article_count = int(s.scalar(select(func.count()).select_from(NewsItem)
                                          .where(NewsItem.event_id == e.id)) or 0)
            e.sources = list(dict.fromkeys((e.sources or [])+[news.source]))
            e.updated_at = utcnow()
            e.importance = max(e.importance or 0, float((job.triage or {}).get('importance', 0)))
            model_key = (job.embedding_cache or {}).get('model', 'unknown')
            if vector:
                # The stored vector and its model provenance always move together.
                e.embedding = vector
                provenance = s.get(EventVector, e.id)
                if provenance is None:
                    s.add(EventVector(event_id=e.id, model_key=model_key))
                else:
                    provenance.model_key = model_key
            result = {'decision': decision, 'event_id': e.id, 'news_id': news.id, 'changes': changes}
            job.assignment = result
            s.flush()
            return result
