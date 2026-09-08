from datetime import datetime

from sqlalchemy import (JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.utcnow()


class Base(DeclarativeBase):
    pass


class NewsItem(Base):
    __tablename__ = "news_items"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(64))
    url: Mapped[str] = mapped_column(String(1024), default="")
    title: Mapped[str] = mapped_column(Text, default="")
    content: Mapped[str] = mapped_column(Text, default="")
    published_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    exact_hash: Mapped[str] = mapped_column(String(64), index=True)
    normalized_hash: Mapped[str] = mapped_column(String(64), index=True)
    embedding: Mapped[list] = mapped_column(JSON, nullable=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id"), nullable=True, index=True)
    dedup_result: Mapped[str] = mapped_column(String(16), default="")   # NEW / UPDATE / DUPLICATE
    pipeline_status: Mapped[str] = mapped_column(String(32), default="pending")
    dropped_at_stage: Mapped[str] = mapped_column(String(16), default="")


Index("ix_news_url", NewsItem.url)


class Event(Base):
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    title: Mapped[str] = mapped_column(Text, default="")
    event_type: Mapped[str] = mapped_column(String(48), index=True)
    entity: Mapped[str] = mapped_column(String(128), default="")
    assets: Mapped[list] = mapped_column(JSON, default=list)
    action: Mapped[str] = mapped_column(String(64), default="")
    target: Mapped[str] = mapped_column(String(128), default="")
    status: Mapped[str] = mapped_column(String(32), default="REPORTED")
    state: Mapped[dict] = mapped_column(JSON, default=dict)
    key_claims: Mapped[list] = mapped_column(JSON, default=list)
    embedding: Mapped[list] = mapped_column(JSON, nullable=True)
    update_count: Mapped[int] = mapped_column(Integer, default=0)
    article_count: Mapped[int] = mapped_column(Integer, default=1)
    importance: Mapped[float] = mapped_column(Float, default=0.0)
    sources: Mapped[list] = mapped_column(JSON, default=list)


class EventUpdate(Base):
    __tablename__ = "event_updates"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id"), index=True)
    news_id: Mapped[int] = mapped_column(ForeignKey("news_items.id"))
    changes: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ModelVote(Base):
    __tablename__ = "model_votes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    news_id: Mapped[int] = mapped_column(ForeignKey("news_items.id"), index=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id"), nullable=True, index=True)
    stage: Mapped[str] = mapped_column(String(16), index=True)
    model_name: Mapped[str] = mapped_column(String(128), index=True)
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    output: Mapped[dict] = mapped_column(JSON, nullable=True)
    error: Mapped[str] = mapped_column(Text, default="")
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Analysis(Base):
    __tablename__ = "analyses"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id"), index=True)
    news_id: Mapped[int] = mapped_column(ForeignKey("news_items.id"))
    stage1: Mapped[dict] = mapped_column(JSON, nullable=True)
    stage2: Mapped[dict] = mapped_column(JSON, nullable=True)
    stage3: Mapped[dict] = mapped_column(JSON, nullable=True)
    stage4: Mapped[dict] = mapped_column(JSON, nullable=True)
    stage5: Mapped[dict] = mapped_column(JSON, nullable=True)
    final: Mapped[dict] = mapped_column(JSON, nullable=True)
    final_layer: Mapped[str] = mapped_column(String(16), default="")   # stage4 / stage5 / final
    is_critical: Mapped[bool] = mapped_column(Boolean, default=False)
    alerted: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Prediction(Base):
    __tablename__ = "predictions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    analysis_id: Mapped[int] = mapped_column(ForeignKey("analyses.id"), index=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id"), index=True)
    news_id: Mapped[int] = mapped_column(ForeignKey("news_items.id"))
    asset: Mapped[str] = mapped_column(String(16), index=True)
    event_type: Mapped[str] = mapped_column(String(48), default="")
    layer: Mapped[str] = mapped_column(String(16), default="")
    direction: Mapped[str] = mapped_column(String(12))
    magnitude: Mapped[str] = mapped_column(String(12))
    expected_min_pct: Mapped[float] = mapped_column(Float, default=0.0)
    expected_max_pct: Mapped[float] = mapped_column(Float, default=0.0)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    horizon_minutes: Mapped[int] = mapped_column(Integer, default=180)
    entry_price: Mapped[float] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="OPEN", index=True)  # OPEN / EVALUATED / CLOSED / NO_PRICE
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Observation(Base):
    __tablename__ = "observations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    prediction_id: Mapped[int] = mapped_column(ForeignKey("predictions.id"), index=True)
    horizon_minutes: Mapped[int] = mapped_column(Integer)
    price: Mapped[float] = mapped_column(Float)
    change_pct: Mapped[float] = mapped_column(Float)
    observed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Outcome(Base):
    __tablename__ = "outcomes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    prediction_id: Mapped[int] = mapped_column(ForeignKey("predictions.id"), unique=True)
    actual_direction: Mapped[str] = mapped_column(String(12))
    actual_change_pct: Mapped[float] = mapped_column(Float)
    direction_correct: Mapped[bool] = mapped_column(Boolean)
    magnitude_error_pct: Mapped[float] = mapped_column(Float)
    score: Mapped[float] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ModelPerformance(Base):
    __tablename__ = "model_performance"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    model_name: Mapped[str] = mapped_column(String(128), index=True)
    stage: Mapped[str] = mapped_column(String(16))
    event_type: Mapped[str] = mapped_column(String(48))
    asset: Mapped[str] = mapped_column(String(16))
    total: Mapped[int] = mapped_column(Integer, default=0)
    correct: Mapped[int] = mapped_column(Integer, default=0)
    score_sum: Mapped[float] = mapped_column(Float, default=0.0)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


Index("ix_perf_key", ModelPerformance.model_name, ModelPerformance.stage,
      ModelPerformance.event_type, ModelPerformance.asset, unique=True)

# Additive schema: existing tables and historical data are never dropped/altered.
class BatchJob(Base):
    __tablename__ = 'batch_jobs'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    news_id: Mapped[int] = mapped_column(ForeignKey('news_items.id'), unique=True)
    content_hash: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(24), default='pending', index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    triage: Mapped[dict] = mapped_column(JSON, nullable=True)
    embedding_cache: Mapped[dict] = mapped_column(JSON, nullable=True)
    assignment: Mapped[dict] = mapped_column(JSON, nullable=True)
    heavy_cache: Mapped[dict] = mapped_column(JSON, nullable=True)
    analysis_id: Mapped[int] = mapped_column(ForeignKey('analyses.id'), nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default='')
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

class AlertOutbox(Base):
    __tablename__ = 'alert_outbox'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    analysis_id: Mapped[int] = mapped_column(ForeignKey('analyses.id'), unique=True)
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), default='pending', index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    last_error: Mapped[str] = mapped_column(Text, default='')
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

class SourceCursor(Base):
    __tablename__ = 'source_cursors'
    name: Mapped[str] = mapped_column(String(256), primary_key=True)
    value: Mapped[int] = mapped_column(Integer, default=0)

class EventVector(Base):
    __tablename__ = 'event_vector_models'
    event_id: Mapped[int] = mapped_column(ForeignKey('events.id'), primary_key=True)
    model_key: Mapped[str] = mapped_column(String(256), index=True)
