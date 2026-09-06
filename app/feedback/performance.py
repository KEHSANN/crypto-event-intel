import logging
from typing import Dict

from ..config import Settings
from ..db.models import Prediction
from ..db.repository import Database

log = logging.getLogger(__name__)


def actual_direction(change_pct: float, band: float) -> str:
    if change_pct > band:
        return "BULLISH"
    if change_pct < -band:
        return "BEARISH"
    return "NEUTRAL"


def direction_correct(predicted: str, actual: str) -> bool:
    if predicted == "MIXED":
        return False  # MIXED پیش‌بینی قابل‌ارزیابی نیست؛ اشتباه حساب می‌شود
    return predicted == actual


def score(pred: Prediction, change_pct: float, dir_ok: bool) -> tuple:
    # خطای مقدار: فاصله تا بازه پیش‌بینی‌شده
    lo, hi = sorted([pred.expected_min_pct, pred.expected_max_pct])
    mag_err = 0.0 if lo <= change_pct <= hi else min(abs(change_pct - lo), abs(change_pct - hi))
    scale = max(abs(hi), abs(lo), 0.5)
    mag_score = max(0.0, 1.0 - mag_err / (scale * 2))
    return round(0.7 * (1.0 if dir_ok else 0.0) + 0.3 * mag_score, 4), round(mag_err, 4)


class PerformanceTracker:
    def __init__(self, settings: Settings, db: Database):
        self.s, self.db = settings, db

    def evaluate(self, pred: Prediction, change_pct: float) -> Dict:
        act = actual_direction(change_pct, self.s.neutral_band_pct)
        ok = direction_correct(pred.direction, act)
        sc, mag_err = score(pred, change_pct, ok)
        self.db.add_outcome(prediction_id=pred.id, actual_direction=act, actual_change_pct=round(change_pct, 4),
                            direction_correct=ok, magnitude_error_pct=mag_err, score=sc)
        # عملکرد سیستم (لایه‌ای که پیش‌بینی نهایی را داد)
        self.db.upsert_performance(f"SYSTEM:{pred.layer}", pred.layer, pred.event_type, pred.asset, ok, sc)
        # عملکرد تک‌تک مدل‌ها در stage4 / stage5 / final برای همین asset
        for stage in ("stage4", "stage5", "final"):
            for v in self.db.votes_for(pred.news_id, stage):
                for a in (v.output or {}).get("assets", []) or []:
                    if isinstance(a, dict) and str(a.get("asset", "")).upper() == pred.asset:
                        d = str(a.get("direction", "NEUTRAL")).upper()
                        m_ok = direction_correct(d, act)
                        self.db.upsert_performance(v.model_name, stage, pred.event_type, pred.asset, m_ok,
                                                   1.0 if m_ok else 0.0)
        log.info("Outcome pred#%d %s predicted=%s actual=%s (%+.2f%%) score=%.2f",
                 pred.id, pred.asset, pred.direction, act, change_pct, sc)
        return {"actual_direction": act, "direction_correct": ok, "score": sc}
