from .models import BatchJob, AlertOutbox, SourceCursor, EventVector
import os
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from .models import (
    Analysis,
    Base,
    Event,
    EventUpdate,
    ModelPerformance,
    ModelVote,
    NewsItem,
    Observation,
    Outcome,
    Prediction,
    utcnow,
)


class Database:
    def __init__(self, url):
        from sqlalchemy import event as sa_event
        if url.startswith('sqlite:///'):
            path = url.replace('sqlite:///','',1)
            if path != ':memory:' and os.path.dirname(path):
                os.makedirs(os.path.dirname(path),exist_ok=True)
        self.engine = create_engine(url,future=True,
            connect_args={'check_same_thread':False,'timeout':30} if url.startswith('sqlite') else {})
        if url.startswith('sqlite'):
            @sa_event.listens_for(self.engine,'connect')
            def configure_sqlite(connection,record):
                cursor = connection.cursor()
                cursor.execute('PRAGMA foreign_keys=ON')
                cursor.execute('PRAGMA busy_timeout=30000')
                cursor.execute('PRAGMA journal_mode=WAL')
                cursor.close()
        Base.metadata.create_all(self.engine)
        self._Session = sessionmaker(self.engine,expire_on_commit=False)

    def news_exists(self, url, exact_hash):
        # Compatibility API: a reused URL is not proof of identical content.
        with self.session() as s:
            return s.scalar(select(NewsItem.id).where(NewsItem.exact_hash == exact_hash)) is not None

    @contextmanager
    def session(self):
        s: Session = self._Session()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()


    def find_news_by_hash(
        self,
        exact_hash: str,
        normalized_hash: str,
    ) -> Optional[NewsItem]:
        with self.session() as s:
            return (
                s.execute(
                    select(NewsItem)
                    .where(
                        (NewsItem.exact_hash == exact_hash)
                        | (NewsItem.normalized_hash == normalized_hash)
                    )
                    .order_by(NewsItem.id.desc())
                )
                .scalars()
                .first()
            )


    def add_news(self, **kw) -> NewsItem:
        with self.session() as s:
            n = NewsItem(**kw)
            s.add(n)
            s.flush()
            return n


    def update_news(self, news_id: int, **kw) -> None:
        with self.session() as s:
            n = s.get(NewsItem, news_id)

            if n is None:
                return

            for k, v in kw.items():
                setattr(n, k, v)


    def recent_events(self, days: int) -> List[Event]:
        since = utcnow() - timedelta(days=days)

        with self.session() as s:
            return list(
                s.execute(
                    select(Event).where(Event.updated_at >= since)
                )
                .scalars()
                .all()
            )


    def get_event(self, event_id: int) -> Optional[Event]:
        with self.session() as s:
            return s.get(Event, event_id)


    def create_event(self, **kw) -> Event:
        with self.session() as s:
            e = Event(**kw)
            s.add(e)
            s.flush()
            return e


    def apply_event_update(
        self,
        event_id: int,
        news_id: int,
        new_state: dict,
        new_claims: List[str],
        status: str,
        changes: dict,
        source: str,
    ) -> None:
        with self.session() as s:
            e = s.get(Event, event_id)

            if e is None:
                return

            merged = dict(e.state or {})
            merged.update(
                {
                    k: v
                    for k, v in new_state.items()
                    if v not in (None, "", [])
                }
            )
            e.state = merged

            claims = list(e.key_claims or [])
            for c in new_claims:
                if c not in claims:
                    claims.append(c)

            e.key_claims = claims[-30:]
            e.status = status or e.status

            # جلوگیری از None
            e.update_count = (e.update_count or 0) + 1
            e.article_count = (e.article_count or 0) + 1

            e.updated_at = utcnow()

            srcs = list(e.sources or [])
            if source and source not in srcs:
                srcs.append(source)

            e.sources = srcs

            s.add(
                EventUpdate(
                    event_id=event_id,
                    news_id=news_id,
                    changes=changes,
                )
            )


    def touch_event_duplicate(self, event_id: int, source: str) -> None:
        with self.session() as s:
            e = s.get(Event, event_id)

            if e is None:
                return

            # جلوگیری از None
            e.article_count = (e.article_count or 0) + 1

            srcs = list(e.sources or [])

            if source and source not in srcs:
                srcs.append(source)

            e.sources = srcs


    def set_event_importance(
        self,
        event_id: int,
        importance: float,
    ) -> None:
        with self.session() as s:
            e = s.get(Event, event_id)

            if e is None:
                return

            e.importance = max(
                e.importance or 0.0,
                importance,
            )


    def event_updates(
        self,
        event_id: int,
        limit: int = 10,
    ) -> List[EventUpdate]:
        with self.session() as s:
            return list(
                s.execute(
                    select(EventUpdate)
                    .where(EventUpdate.event_id == event_id)
                    .order_by(EventUpdate.id.desc())
                    .limit(limit)
                )
                .scalars()
                .all()
            )


    def add_votes(self, rows: List[dict]) -> None:
        with self.session() as s:
            s.add_all([ModelVote(**r) for r in rows])


    def votes_for(
        self,
        news_id: int,
        stage: str,
    ) -> List[ModelVote]:
        with self.session() as s:
            return list(
                s.execute(
                    select(ModelVote).where(
                        (ModelVote.news_id == news_id)
                        & (ModelVote.stage == stage)
                        & (ModelVote.ok.is_(True))
                    )
                )
                .scalars()
                .all()
            )


    def create_analysis(self, **kw) -> Analysis:
        with self.session() as s:
            a = Analysis(**kw)
            s.add(a)
            s.flush()
            return a


    def update_analysis(
        self,
        analysis_id: int,
        **kw,
    ) -> None:
        with self.session() as s:
            a = s.get(Analysis, analysis_id)

            if a is None:
                return

            for k, v in kw.items():
                setattr(a, k, v)


    def recent_analyses(
        self,
        limit: int = 5,
    ) -> List[Analysis]:
        with self.session() as s:
            return list(
                s.execute(
                    select(Analysis)
                    .where(Analysis.alerted.is_(True))
                    .order_by(Analysis.id.desc())
                    .limit(limit)
                )
                .scalars()
                .all()
            )


    def related_events(
        self,
        event_type: str,
        assets: List[str],
        exclude_id: int,
        days: int = 30,
        limit: int = 3,
    ) -> List[Dict]:
        """رویدادهای مشابه گذشته همراه با نتیجه پیش‌بینی‌شان (برای Stage 5)."""

        since = utcnow() - timedelta(days=days)

        with self.session() as s:
            evs = (
                s.execute(
                    select(Event)
                    .where(
                        (Event.event_type == event_type)
                        & (Event.id != exclude_id)
                        & (Event.created_at >= since)
                    )
                    .order_by(
                        Event.importance.desc(),
                        Event.id.desc(),
                    )
                    .limit(limit * 3)
                )
                .scalars()
                .all()
            )

            out = []

            for e in evs:
                if assets and not set(assets) & set(e.assets or []):
                    continue

                preds = (
                    s.execute(
                        select(Prediction, Outcome)
                        .join(
                            Outcome,
                            Outcome.prediction_id == Prediction.id,
                            isouter=True,
                        )
                        .where(Prediction.event_id == e.id)
                    )
                    .all()
                )

                out.append(
                    {
                        "event_id": e.id,
                        "title": e.title,
                        "date": e.created_at.isoformat(),
                        "status": e.status,
                        "state": e.state,
                        "predictions": [
                            {
                                "asset": p.asset,
                                "direction": p.direction,
                                "expected": [
                                    p.expected_min_pct,
                                    p.expected_max_pct,
                                ],
                                "actual_change_pct": (
                                    o.actual_change_pct
                                    if o
                                    else None
                                ),
                                "direction_correct": (
                                    o.direction_correct
                                    if o
                                    else None
                                ),
                            }
                            for p, o in preds
                        ],
                    }
                )

                if len(out) >= limit:
                    break

            return out


    def create_prediction(self, **kw) -> Prediction:
        with self.session() as s:
            p = Prediction(**kw)
            s.add(p)
            s.flush()
            return p


    def open_predictions(self) -> List[Prediction]:
        with self.session() as s:
            return list(
                s.execute(
                    select(Prediction).where(
                        Prediction.status.in_(
                            ["OPEN", "EVALUATED"]
                        )
                    )
                )
                .scalars()
                .all()
            )


    def observed_horizons(
        self,
        prediction_id: int,
    ) -> List[int]:
        with self.session() as s:
            return [
                r[0]
                for r in s.execute(
                    select(Observation.horizon_minutes).where(
                        Observation.prediction_id == prediction_id
                    )
                ).all()
            ]


    def add_observation(self, **kw) -> None:
        with self.session() as s:
            s.add(Observation(**kw))


    def set_prediction_status(
        self,
        prediction_id: int,
        status: str,
    ) -> None:
        with self.session() as s:
            p = s.get(Prediction, prediction_id)

            if p is not None:
                p.status = status


    def has_outcome(self, prediction_id: int) -> bool:
        with self.session() as s:
            return (
                s.execute(
                    select(Outcome.id).where(
                        Outcome.prediction_id == prediction_id
                    )
                ).first()
                is not None
            )


    def add_outcome(self, **kw) -> Outcome:
        with self.session() as s:
            o = Outcome(**kw)
            s.add(o)
            s.flush()
            return o


    def upsert_performance(
        self,
        model_name: str,
        stage: str,
        event_type: str,
        asset: str,
        correct: bool,
        score: float,
    ) -> None:
        with self.session() as s:
            row = (
                s.execute(
                    select(ModelPerformance).where(
                        (ModelPerformance.model_name == model_name)
                        & (ModelPerformance.stage == stage)
                        & (
                            ModelPerformance.event_type
                            == event_type
                        )
                        & (ModelPerformance.asset == asset)
                    )
                )
                .scalars()
                .first()
            )

            if row is None:
                row = ModelPerformance(
                    model_name=model_name,
                    stage=stage,
                    event_type=event_type,
                    asset=asset,
                )
                s.add(row)
                s.flush()

            # --------------------------------------------------
            # FIX:
            # SQLite / DB may contain NULL in old performance rows.
            # Always normalize nullable numeric fields to zero.
            # --------------------------------------------------
            row.total = (row.total or 0) + 1
            row.correct = (row.correct or 0) + (
                1 if correct else 0
            )
            row.score_sum = (row.score_sum or 0.0) + (
                score or 0.0
            )

            row.updated_at = utcnow()


    def performance_report(self) -> List[Dict]:
        with self.session() as s:
            rows = (
                s.execute(
                    select(
                        ModelPerformance.model_name,
                        ModelPerformance.stage,
                        func.sum(ModelPerformance.total),
                        func.sum(ModelPerformance.correct),
                        func.sum(ModelPerformance.score_sum),
                    )
                    .group_by(
                        ModelPerformance.model_name,
                        ModelPerformance.stage,
                    )
                )
                .all()
            )

            return [
                {
                    "model": m,
                    "stage": st,
                    "total": int(t or 0),
                    "accuracy": (c or 0) / t if t else 0.0,
                    "avg_score": (
                        (sc or 0) / t if t else 0.0
                    ),
                }
                for m, st, t, c, sc in rows
            ]


    def performance_by_event_type(
        self,
        model_name: str,
    ) -> List[Dict]:
        with self.session() as s:
            rows = (
                s.execute(
                    select(
                        ModelPerformance.event_type,
                        ModelPerformance.asset,
                        ModelPerformance.total,
                        ModelPerformance.correct,
                    ).where(
                        ModelPerformance.model_name
                        == model_name
                    )
                )
                .all()
            )

            return [
                {
                    "event_type": et,
                    "asset": a,
                    "total": t or 0,
                    "accuracy": (
                        (c or 0) / t if t else 0
                    ),
                }
                for et, a, t, c in rows
            ]


    def stats(self) -> Dict[str, int]:
        with self.session() as s:

            def cnt(model, *conds):
                q = select(func.count()).select_from(model)

                for c in conds:
                    q = q.where(c)

                return int(
                    s.execute(q).scalar() or 0
                )

            return {
                "news": cnt(NewsItem),
                "events": cnt(Event),
                "duplicates": cnt(
                    NewsItem,
                    NewsItem.dedup_result == "DUPLICATE",
                ),
                "updates": cnt(
                    NewsItem,
                    NewsItem.dedup_result == "UPDATE",
                ),
                "analyses": cnt(Analysis),
                "alerts": cnt(
                    Analysis,
                    Analysis.alerted.is_(True),
                ),
                "critical": cnt(
                    Analysis,
                    Analysis.is_critical.is_(True),
                ),
                "predictions": cnt(Prediction),
                "outcomes": cnt(Outcome),
            }



    # ---------- Durable batch pipeline (single worker process) ----------
    def enqueue_news(self, raw, keep=True, reason=''):
        from sqlalchemy.exc import IntegrityError
        from ..utils.text import exact_hash, normalized_hash
        eh, nh = exact_hash(raw.title,raw.content), normalized_hash(raw.title,raw.content)
        try:
            with self.session() as s:
                # URL alone is NOT an identity: revised content at a stable URL is new input.
                if s.scalar(select(BatchJob.id).where(BatchJob.content_hash == nh)) is not None:
                    return None
                prior = s.scalar(select(NewsItem.id).where(
                    (NewsItem.exact_hash == eh) | (NewsItem.normalized_hash == nh)))
                if prior is not None:
                    return None
                news = NewsItem(source=raw.source[:64],url=raw.url[:1024],title=raw.title,
                    content=raw.content,published_at=raw.published_at,exact_hash=eh,normalized_hash=nh,
                    pipeline_status='queued' if keep else 'dropped',dropped_at_stage='' if keep else 'prefilter')
                s.add(news)
                s.flush()
                job = BatchJob(news_id=news.id,content_hash=nh,status='pending' if keep else 'filtered',last_error=reason)
                s.add(job)
                s.flush()
                return job.id
        except IntegrityError:
            # Concurrent identical enqueue: UNIQUE(content_hash) wins atomically.
            with self.session() as s:
                if s.scalar(select(BatchJob.id).where(BatchJob.content_hash == nh)) is not None:
                    return None
            raise

    def recover_batch_jobs(self):
        # Only called after the ingestor holds the process lock. Completed checkpoints survive.
        with self.session() as s:
            for job in s.scalars(select(BatchJob).where(BatchJob.status == 'processing')):
                job.status, job.next_attempt = 'retry', utcnow()
                job.attempts = max(0,(job.attempts or 0)-1)
                job.last_error = 'recovered interrupted worker'

    def claim_batch_jobs(self, limit):
        with self.session() as s:
            rows = s.execute(select(BatchJob,NewsItem).join(NewsItem,NewsItem.id == BatchJob.news_id)
                .where(BatchJob.status.in_(['pending','retry']),BatchJob.next_attempt <= utcnow())
                .order_by(BatchJob.next_attempt,BatchJob.id).limit(limit)).all()
            for job, news in rows:
                job.status = 'processing'
                job.attempts = (job.attempts or 0)+1
                job.updated_at = utcnow()
            s.flush()
            return list(rows)

    def batch_job(self, job_id):
        with self.session() as s:
            return s.get(BatchJob,job_id)

    def checkpoint_job(self, job_id, **values):
        allowed = {'triage','embedding_cache','heavy_cache'}
        if not values.keys() <= allowed:
            raise ValueError('unsupported checkpoint fields')
        with self.session() as s:
            job = s.get(BatchJob,job_id)
            for key, value in values.items():
                setattr(job,key,value)
            job.updated_at = utcnow()

    def finish_job(self, job_id, stage, duplicate=False):
        with self.session() as s:
            job = s.get(BatchJob,job_id)
            if job.status == 'done':
                return
            job.status,job.updated_at = 'done',utcnow()
            news = s.get(NewsItem,job.news_id)
            news.pipeline_status = 'dropped'
            news.dropped_at_stage = stage
            if duplicate:
                news.dedup_result = 'DUPLICATE'

    def defer_job(self, job_id, error, settings, penalize=True):
        with self.session() as s:
            job = s.get(BatchJob,job_id)
            if job.status != 'processing':
                return
            if not penalize:
                job.attempts = max(0,(job.attempts or 0)-1)
            dead = (job.attempts or 0) >= settings.max_job_attempts
            job.status = 'dead' if dead else 'retry'
            delay = min(3600,settings.retry_delay_seconds * 2**min(max(job.attempts-1,0),5))
            job.next_attempt = utcnow()+timedelta(seconds=delay)
            job.last_error = str(error)[:500]
            job.updated_at = utcnow()
            s.get(NewsItem,job.news_id).pipeline_status = job.status

    def candidate_events(self, days, limit, model_key=None):
        with self.session() as s:
            query = select(Event).where(Event.updated_at >= utcnow()-timedelta(days=days))
            if model_key is not None:
                query = query.join(EventVector,EventVector.event_id == Event.id).where(EventVector.model_key == model_key)
            return list(s.scalars(query.order_by(Event.updated_at.desc(),Event.id.desc()).limit(limit)))

    def assign_batch_event(self, job_id, facts, vector, matched_id=None, changes=None):
        # Event creation/update and news/job assignment share ONE transaction.
        with self.session() as s:
            job = s.get(BatchJob,job_id)
            if job.assignment:
                return dict(job.assignment)
            news = s.get(NewsItem,job.news_id)
            event = s.get(Event,matched_id) if matched_id else None
            if event is None:
                event = Event(title=facts.get('summary') or news.title,event_type=facts['event_type'],
                    entity=facts['entity'],assets=facts['assets'],action=facts['action'],target=facts['target'],
                    status=facts['status'],state=facts['state'],key_claims=facts['key_claims'],
                    embedding=vector,sources=[news.source])
                s.add(event)
                s.flush()
                decision = 'NEW'
            else:
                decision = 'UPDATE' if changes else 'DUPLICATE'
                event.article_count = (event.article_count or 0)+1
                event.sources = list(dict.fromkeys((event.sources or [])+[news.source]))
                if changes:
                    state = dict(event.state or {})
                    state.update({k:v for k,v in facts['state'].items() if v not in (None,'',[])})
                    event.state = state
                    event.key_claims = list(dict.fromkeys((event.key_claims or [])+facts['key_claims']))[-30:]
                    event.status, event.updated_at = facts['status'],utcnow()
                    event.update_count = (event.update_count or 0)+1
                    event.assets = list(dict.fromkeys((event.assets or [])+facts['assets']))[:8]
                    event.embedding = vector
                    s.add(EventUpdate(event_id=event.id,news_id=news.id,changes=changes))
            provenance = s.get(EventVector,event.id)
            model_key = (job.embedding_cache or {}).get('model','unknown')
            if provenance is None:
                s.add(EventVector(event_id=event.id,model_key=model_key))
            else:
                provenance.model_key = model_key
            news.event_id,news.dedup_result,news.embedding = event.id,decision,vector
            event.importance = max(event.importance or 0,float((job.triage or {}).get('importance',0)))
            data = {'decision':decision,'event_id':event.id,'news_id':news.id,'changes':changes or {}}
            job.assignment = data
            s.flush()
            return data

    def finalize_batch_event(self, job_ids, leader_id, heavy, prediction_rows, alert_text=None):
        # Single durable commit: analysis + predictions + outbox + every job completion.
        with self.session() as s:
            leader = s.get(BatchJob,leader_id)
            if leader.analysis_id:
                return leader.analysis_id
            event_id = leader.assignment['event_id']
            triage = leader.triage
            analysis = Analysis(event_id=event_id,news_id=leader.news_id,
                stage1={'decision':triage['decision'],'model':triage['model']},
                stage2={'importance':triage['importance'],'reason':triage['reason']},
                final=heavy,final_layer='heavy',is_critical=heavy.get('is_critical',False))
            s.add(analysis)
            s.flush()
            for row in prediction_rows:
                s.add(Prediction(analysis_id=analysis.id,event_id=event_id,news_id=leader.news_id,**row))
            if alert_text:
                s.add(AlertOutbox(analysis_id=analysis.id,text=alert_text))
            for ident in job_ids:
                job = s.get(BatchJob,ident)
                job.status,job.analysis_id,job.updated_at = 'done',analysis.id,utcnow()
                s.get(NewsItem,job.news_id).pipeline_status = 'done'
            return analysis.id

    def due_alerts(self, limit=10):
        with self.session() as s:
            return list(s.scalars(select(AlertOutbox).where(AlertOutbox.status == 'pending',
                AlertOutbox.next_attempt <= utcnow()).order_by(AlertOutbox.id).limit(limit)))

    def finish_alert(self, ident, sent, error=''):
        with self.session() as s:
            row = s.get(AlertOutbox,ident)
            row.attempts = (row.attempts or 0)+1
            if sent:
                row.status = 'sent'
                s.get(Analysis,row.analysis_id).alerted = True
            else:
                row.status = 'dead' if row.attempts >= 10 else 'pending'
                row.next_attempt = utcnow()+timedelta(seconds=min(3600,60*2**min(row.attempts,6)))
                row.last_error = str(error)[:250]

    def batch_stats(self):
        with self.session() as s:
            return {status:int(n) for status,n in s.execute(select(BatchJob.status,func.count())
                .group_by(BatchJob.status))}

    def source_cursor(self, name):
        with self.session() as s:
            row = s.get(SourceCursor,name)
            return row.value if row else 0

    def set_source_cursor(self, name, value):
        with self.session() as s:
            row = s.get(SourceCursor,name)
            if row is None:
                s.add(SourceCursor(name=name,value=value))
            else:
                row.value = max(row.value,value)
