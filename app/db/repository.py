import os
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from .models import (Analysis, Base, Event, EventUpdate, ModelPerformance, ModelVote, NewsItem,
                     Observation, Outcome, Prediction, utcnow)


class Database:
    def __init__(self, url: str):
        if url.startswith("sqlite:///"):
            path = url.replace("sqlite:///", "", 1)
            d = os.path.dirname(path)
            if d:
                os.makedirs(d, exist_ok=True)
        self.engine = create_engine(url, future=True, connect_args={"check_same_thread": False}
                                    if url.startswith("sqlite") else {})
        Base.metadata.create_all(self.engine)
        self._Session = sessionmaker(self.engine, expire_on_commit=False)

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

    # ---------- News ----------
    def news_exists(self, url: str, exact_hash: str) -> bool:
        with self.session() as s:
            q = select(NewsItem.id).where((NewsItem.exact_hash == exact_hash) |
                                          ((NewsItem.url == url) & (NewsItem.url != "")))
            return s.execute(q).first() is not None

    def find_news_by_hash(self, exact_hash: str, normalized_hash: str) -> Optional[NewsItem]:
        with self.session() as s:
            return s.execute(select(NewsItem).where(
                (NewsItem.exact_hash == exact_hash) | (NewsItem.normalized_hash == normalized_hash)
            ).order_by(NewsItem.id.desc())).scalars().first()

    def add_news(self, **kw) -> NewsItem:
        with self.session() as s:
            n = NewsItem(**kw)
            s.add(n)
            s.flush()
            return n

    def update_news(self, news_id: int, **kw) -> None:
        with self.session() as s:
            n = s.get(NewsItem, news_id)
            for k, v in kw.items():
                setattr(n, k, v)

    # ---------- Events ----------
    def recent_events(self, days: int) -> List[Event]:
        since = utcnow() - timedelta(days=days)
        with self.session() as s:
            return list(s.execute(select(Event).where(Event.updated_at >= since)).scalars().all())

    def get_event(self, event_id: int) -> Optional[Event]:
        with self.session() as s:
            return s.get(Event, event_id)

    def create_event(self, **kw) -> Event:
        with self.session() as s:
            e = Event(**kw)
            s.add(e)
            s.flush()
            return e

    def apply_event_update(self, event_id: int, news_id: int, new_state: dict, new_claims: List[str],
                           status: str, changes: dict, source: str) -> None:
        with self.session() as s:
            e = s.get(Event, event_id)
            merged = dict(e.state or {})
            merged.update({k: v for k, v in new_state.items() if v not in (None, "", [])})
            e.state = merged
            claims = list(e.key_claims or [])
            for c in new_claims:
                if c not in claims:
                    claims.append(c)
            e.key_claims = claims[-30:]
            e.status = status or e.status
            e.update_count += 1
            e.article_count += 1
            e.updated_at = utcnow()
            srcs = list(e.sources or [])
            if source and source not in srcs:
                srcs.append(source)
            e.sources = srcs
            s.add(EventUpdate(event_id=event_id, news_id=news_id, changes=changes))

    def touch_event_duplicate(self, event_id: int, source: str) -> None:
        with self.session() as s:
            e = s.get(Event, event_id)
            e.article_count += 1
            srcs = list(e.sources or [])
            if source and source not in srcs:
                srcs.append(source)
            e.sources = srcs

    def set_event_importance(self, event_id: int, importance: float) -> None:
        with self.session() as s:
            e = s.get(Event, event_id)
            e.importance = max(e.importance or 0.0, importance)

    def event_updates(self, event_id: int, limit: int = 10) -> List[EventUpdate]:
        with self.session() as s:
            return list(s.execute(select(EventUpdate).where(EventUpdate.event_id == event_id)
                                  .order_by(EventUpdate.id.desc()).limit(limit)).scalars().all())

    # ---------- Votes / Analysis ----------
    def add_votes(self, rows: List[dict]) -> None:
        with self.session() as s:
            s.add_all([ModelVote(**r) for r in rows])

    def votes_for(self, news_id: int, stage: str) -> List[ModelVote]:
        with self.session() as s:
            return list(s.execute(select(ModelVote).where(
                (ModelVote.news_id == news_id) & (ModelVote.stage == stage) & (ModelVote.ok.is_(True))
            )).scalars().all())

    def create_analysis(self, **kw) -> Analysis:
        with self.session() as s:
            a = Analysis(**kw)
            s.add(a)
            s.flush()
            return a

    def update_analysis(self, analysis_id: int, **kw) -> None:
        with self.session() as s:
            a = s.get(Analysis, analysis_id)
            for k, v in kw.items():
                setattr(a, k, v)

    def recent_analyses(self, limit: int = 5) -> List[Analysis]:
        with self.session() as s:
            return list(s.execute(select(Analysis).where(Analysis.alerted.is_(True))
                                  .order_by(Analysis.id.desc()).limit(limit)).scalars().all())

    def related_events(self, event_type: str, assets: List[str], exclude_id: int, days: int = 30,
                       limit: int = 3) -> List[Dict]:
        """رویدادهای مشابه گذشته همراه با نتیجه پیش‌بینی‌شان (برای Stage 5)."""
        since = utcnow() - timedelta(days=days)
        with self.session() as s:
            evs = s.execute(select(Event).where((Event.event_type == event_type) & (Event.id != exclude_id) &
                                                (Event.created_at >= since))
                            .order_by(Event.importance.desc(), Event.id.desc()).limit(limit * 3)).scalars().all()
            out = []
            for e in evs:
                if assets and not set(assets) & set(e.assets or []):
                    continue
                preds = s.execute(select(Prediction, Outcome).join(Outcome, Outcome.prediction_id == Prediction.id,
                                                                   isouter=True)
                                  .where(Prediction.event_id == e.id)).all()
                out.append({
                    "event_id": e.id, "title": e.title, "date": e.created_at.isoformat(), "status": e.status,
                    "state": e.state,
                    "predictions": [{
                        "asset": p.asset, "direction": p.direction, "expected": [p.expected_min_pct, p.expected_max_pct],
                        "actual_change_pct": o.actual_change_pct if o else None,
                        "direction_correct": o.direction_correct if o else None,
                    } for p, o in preds],
                })
                if len(out) >= limit:
                    break
            return out

    # ---------- Predictions / Feedback ----------
    def create_prediction(self, **kw) -> Prediction:
        with self.session() as s:
            p = Prediction(**kw)
            s.add(p)
            s.flush()
            return p

    def open_predictions(self) -> List[Prediction]:
        with self.session() as s:
            return list(s.execute(select(Prediction).where(Prediction.status.in_(["OPEN", "EVALUATED"])))
                        .scalars().all())

    def observed_horizons(self, prediction_id: int) -> List[int]:
        with self.session() as s:
            return [r[0] for r in s.execute(select(Observation.horizon_minutes)
                                            .where(Observation.prediction_id == prediction_id)).all()]

    def add_observation(self, **kw) -> None:
        with self.session() as s:
            s.add(Observation(**kw))

    def set_prediction_status(self, prediction_id: int, status: str) -> None:
        with self.session() as s:
            s.get(Prediction, prediction_id).status = status

    def has_outcome(self, prediction_id: int) -> bool:
        with self.session() as s:
            return s.execute(select(Outcome.id).where(Outcome.prediction_id == prediction_id)).first() is not None

    def add_outcome(self, **kw) -> Outcome:
        with self.session() as s:
            o = Outcome(**kw)
            s.add(o)
            s.flush()
            return o

    def upsert_performance(self, model_name: str, stage: str, event_type: str, asset: str,
                           correct: bool, score: float) -> None:
        with self.session() as s:
            row = s.execute(select(ModelPerformance).where(
                (ModelPerformance.model_name == model_name) & (ModelPerformance.stage == stage) &
                (ModelPerformance.event_type == event_type) & (ModelPerformance.asset == asset)
            )).scalars().first()
            if row is None:
                row = ModelPerformance(model_name=model_name, stage=stage, event_type=event_type, asset=asset)
                s.add(row)
            row.total += 1
            row.correct += 1 if correct else 0
            row.score_sum += score
            row.updated_at = utcnow()

    def performance_report(self) -> List[Dict]:
        with self.session() as s:
            rows = s.execute(select(ModelPerformance.model_name, ModelPerformance.stage,
                                    func.sum(ModelPerformance.total), func.sum(ModelPerformance.correct),
                                    func.sum(ModelPerformance.score_sum))
                             .group_by(ModelPerformance.model_name, ModelPerformance.stage)).all()
            return [{"model": m, "stage": st, "total": int(t or 0),
                     "accuracy": (c or 0) / t if t else 0.0, "avg_score": (sc or 0) / t if t else 0.0}
                    for m, st, t, c, sc in rows]

    def performance_by_event_type(self, model_name: str) -> List[Dict]:
        with self.session() as s:
            rows = s.execute(select(ModelPerformance.event_type, ModelPerformance.asset, ModelPerformance.total,
                                    ModelPerformance.correct)
                             .where(ModelPerformance.model_name == model_name)).all()
            return [{"event_type": et, "asset": a, "total": t, "accuracy": c / t if t else 0} for et, a, t, c in rows]

    def stats(self) -> Dict[str, int]:
        with self.session() as s:
            def cnt(model, *conds):
                q = select(func.count()).select_from(model)
                for c in conds:
                    q = q.where(c)
                return int(s.execute(q).scalar() or 0)
            return {
                "news": cnt(NewsItem), "events": cnt(Event),
                "duplicates": cnt(NewsItem, NewsItem.dedup_result == "DUPLICATE"),
                "updates": cnt(NewsItem, NewsItem.dedup_result == "UPDATE"),
                "analyses": cnt(Analysis), "alerts": cnt(Analysis, Analysis.alerted.is_(True)),
                "critical": cnt(Analysis, Analysis.is_critical.is_(True)),
                "predictions": cnt(Prediction), "outcomes": cnt(Outcome),
            }
