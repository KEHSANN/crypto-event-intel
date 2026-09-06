import asyncio
import logging
from datetime import datetime

from ..config import Settings
from ..db.repository import Database
from .performance import PerformanceTracker
from .prices import PriceClient

log = logging.getLogger(__name__)


class Observer:
    """
    Prediction → Observation (T+15m, 1h, 3h, 6h, 24h) → Outcome (در افق پیش‌بینی) → Model Performance
    """

    def __init__(self, settings: Settings, db: Database, prices: PriceClient, interval: int = 60):
        self.s, self.db, self.prices, self.interval = settings, db, prices, interval
        self.tracker = PerformanceTracker(settings, db)

    async def tick(self) -> None:
        now = datetime.utcnow()
        for pred in self.db.open_predictions():
            if not pred.entry_price:
                self.db.set_prediction_status(pred.id, "NO_PRICE")
                continue
            elapsed = (now - pred.created_at).total_seconds() / 60.0
            done = set(self.db.observed_horizons(pred.id))
            due = [h for h in self.s.observe_horizons if h <= elapsed and h not in done]
            if not due:
                continue
            price = await self.prices.price(pred.asset)
            if price is None:
                continue
            change = (price - pred.entry_price) / pred.entry_price * 100.0
            for h in due:
                self.db.add_observation(prediction_id=pred.id, horizon_minutes=h, price=price,
                                        change_pct=round(change, 4))
                done.add(h)
            # ارزیابی در افق پیش‌بینی
            target_h = min(self.s.observe_horizons, key=lambda x: abs(x - pred.horizon_minutes))
            if target_h in done and not self.db.has_outcome(pred.id):
                self.tracker.evaluate(pred, change)
                self.db.set_prediction_status(pred.id, "EVALUATED")
            if max(self.s.observe_horizons) in done:
                self.db.set_prediction_status(pred.id, "CLOSED")

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception as e:  # noqa: BLE001
                log.exception("Observer error: %s", e)
            await asyncio.sleep(self.interval)
