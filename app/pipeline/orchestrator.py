import json
import logging
from typing import Dict, List, Optional

from ..config import Settings
from ..db.repository import Database
from ..feedback.prices import PriceClient
from ..providers.router import LLMRouter, ModelResult
from ..sources.base import RawNews
from ..telegram.formatter import format_alert
from ..utils.text import truncate
from .consensus import mag_rank, max_magnitude
from .prompts import article_block
from .stage0_dedup import Stage0
from .stage1_relevance import Stage1
from .stage2_market import Stage2
from .stage_heavy import HeavyAnalysis

log = logging.getLogger(__name__)


class Pipeline:

    def __init__(
        self,
        settings: Settings,
        db: Database,
        router: LLMRouter,
        bot,
        prices: PriceClient,
    ):
        self.s = settings
        self.db = db
        self.router = router
        self.bot = bot
        self.prices = prices

        self.stage0 = Stage0(
            settings,
            db,
            router,
        )

        self.stage1 = Stage1(
            settings,
            router,
        )

        self.stage2 = Stage2(
            settings,
            router,
        )

        self.heavy = HeavyAnalysis(
            settings,
            router,
        )

    # ------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------

    def _save_votes(
        self,
        news_id: int,
        event_id: Optional[int],
        stage: str,
        results: List[ModelResult],
    ) -> None:

        self.db.add_votes(
            [
                {
                    "news_id":
                        news_id,

                    "event_id":
                        event_id,

                    "stage":
                        stage,

                    "model_name":
                        result.spec.name,

                    "ok":
                        result.ok,

                    "output":
                        (
                            result.data
                            if result.ok
                            else None
                        ),

                    "error":
                        result.error,

                    "latency_ms":
                        result.latency_ms,
                }

                for result in results
            ]
        )

    def _drop(
        self,
        news_id: int,
        stage: str,
    ) -> None:

        self.db.update_news(
            news_id,
            pipeline_status="dropped",
            dropped_at_stage=stage,
        )

    async def _market_context(
        self,
        assets: List[str],
    ) -> str:

        lines = []

        for asset in dict.fromkeys(
            ["BTC"] + assets
        ):

            snap = await self.prices.snapshot(
                asset
            )

            if snap:

                lines.append(
                    f"{asset}: "
                    f"price={snap['price']:.4g} "
                    f"24h_change={snap['change_24h']:+.2f}% "
                    f"24h_volume_usd="
                    f"{snap['volume_usd']:.3g}"
                )

        return (
            "\n".join(lines)
            or "unavailable"
        )

    async def _store_predictions(
        self,
        analysis_id: int,
        event_id: int,
        news_id: int,
        event_type: str,
        layer: str,
        assets: Dict[str, dict],
    ) -> None:

        for asset, data in assets.items():

            entry = await self.prices.price(
                asset
            )

            self.db.create_prediction(
                analysis_id=analysis_id,
                event_id=event_id,
                news_id=news_id,
                asset=asset,
                event_type=event_type,
                layer=layer,
                direction=data["direction"],
                magnitude=data["magnitude"],
                expected_min_pct=
                    data["expected_min_pct"],
                expected_max_pct=
                    data["expected_max_pct"],
                confidence=
                    data["confidence"],
                horizon_minutes=
                    data["horizon_minutes"],
                entry_price=entry,
                status=(
                    "OPEN"
                    if entry
                    else "NO_PRICE"
                ),
            )

    # ------------------------------------------------------------
    # main
    # ------------------------------------------------------------

    async def process(
        self,
        raw: RawNews,
    ) -> None:

        # ========================================================
        # STAGE 0
        # ========================================================

        s0 = await self.stage0.run(
            raw
        )

        if (
            s0.decision == "DUPLICATE"
            or s0.event is None
        ):
            return

        news_id = s0.news_id
        event = s0.event

        article = article_block(
            raw.title,
            truncate(
                raw.content,
                3000,
            ),
            raw.source,
            (
                raw.published_at.isoformat()
                if raw.published_at
                else "unknown"
            ),
        )

        if s0.decision == "UPDATE":

            article += (
                "\n\nNOTE: This is an UPDATE "
                "to a tracked event. "
                "Changed fields: "
                + json.dumps(
                    s0.changes,
                    ensure_ascii=False,
                    default=str,
                )[:800]
            )

        facts_block = json.dumps(
            s0.facts,
            ensure_ascii=False,
            default=str,
        )[:2000]

        # ========================================================
        # STAGE 1 — RELEVANCE
        # ========================================================

        s1, r1 = await self.stage1.run(
            article
        )

        self._save_votes(
            news_id,
            event.id,
            "stage1",
            r1,
        )

        if s1["decision"] == "REMOVE":

            self._drop(
                news_id,
                "stage1",
            )

            log.info(
                "Stage1 REMOVE "
                "(%d/%d) %s",
                s1["remove_count"],
                s1["responding"],
                raw.title[:60],
            )

            return

        # ========================================================
        # STAGE 2 — IMPORTANCE
        # ========================================================

        s2, r2 = await self.stage2.run(
            article,
            facts_block,
        )

        self._save_votes(
            news_id,
            event.id,
            "stage2",
            r2,
        )

        importance = float(
            s2.get(
                "importance",
                0.0,
            )
        )

        self.db.set_event_importance(
            event.id,
            importance,
        )

        log.info(
            "Stage2 importance=%.2f "
            "threshold=%.2f "
            "event#%d",
            importance,
            self.s.heavy_min_importance,
            event.id,
        )

        # ========================================================
        # IMPORTANCE GATE
        # ========================================================

        if (
            importance
            < self.s.heavy_min_importance
        ):

            self._drop(
                news_id,
                "stage2",
            )

            log.info(
                "Stage2 STOP "
                "event#%d "
                "(importance=%.2f)",
                event.id,
                importance,
            )

            return

        # ========================================================
        # HEAVY ANALYSIS
        #
        # جایگزین:
        # Stage 3
        # Stage 4
        # Stage 5
        # ========================================================

        log.info(
            "Heavy Analysis triggered "
            "for event#%d "
            "(importance=%.2f)",
            event.id,
            importance,
        )

        # Event را دوباره می‌گیریم تا آخرین state را داشته باشیم.
        event = self.db.get_event(
            event.id
        )

        if event is None:

            log.error(
                "Event #%d disappeared "
                "before Heavy Analysis",
                s0.event.id,
            )

            self._drop(
                news_id,
                "heavy",
            )

            return

        event_dump = {
            "id":
                event.id,

            "type":
                event.event_type,

            "entity":
                event.entity,

            "assets":
                event.assets,

            "action":
                event.action,

            "target":
                event.target,

            "status":
                event.status,

            "state":
                event.state,

            "key_claims":
                event.key_claims,

            "article_count":
                event.article_count,

            "sources":
                event.sources,

            "first_seen":
                event.created_at,
        }

        history = [
            {
                "at":
                    update.created_at,

                "changes":
                    update.changes,
            }

            for update
            in self.db.event_updates(
                event.id
            )
        ]

        # در این معماری هنوز asset analysis
        # انجام نشده، بنابراین market context
        # را با BTC به عنوان anchor می‌گیریم.
        market_ctx = await self._market_context(
            []
        )

        # Related events می‌توانند با assetهای
        # خود Event پیدا شوند.
        related = self.db.related_events(
            event.event_type,
            event.assets or [],
            event.id,
        )

        heavy_context = (
            HeavyAnalysis.build_context(
                article=article,
                event_dump=event_dump,
                history=history,
                related=related,
                market_ctx=market_ctx,
                stage2=s2,
            )
        )

        heavy, rh = await self.heavy.run(
            heavy_context
        )

        self._save_votes(
            news_id,
            event.id,
            "heavy",
            rh,
        )

        # ========================================================
        # HEAVY FAILED
        # ========================================================

        if (
            heavy.get(
                "fallback_exhausted",
                False,
            )
            or not heavy.get(
                "assets"
            )
        ):

            self._drop(
                news_id,
                "heavy",
            )

            log.warning(
                "Heavy Analysis failed "
                "for event#%d",
                event.id,
            )

            return

        # ========================================================
        # SAVE ANALYSIS
        # ========================================================

        analysis = self.db.create_analysis(
            event_id=event.id,
            news_id=news_id,

            stage1=s1,
            stage2=s2,

            # Stage 3/4/5 دیگر اجرا نمی‌شوند.
            stage3=None,
            stage4=None,
            stage5=None,

            # خروجی اصلی اکنون Heavy است.
            final=heavy,
            final_layer="heavy",

            is_critical=bool(
                heavy.get(
                    "is_critical",
                    False,
                )
            ),
        )

        self.db.update_news(
            news_id,
            pipeline_status="heavy",
        )

        # ========================================================
        # PREDICTIONS
        # ========================================================

        await self._store_predictions(
            analysis.id,
            event.id,
            news_id,
            event.event_type,
            "heavy",
            heavy["assets"],
        )

        # ========================================================
        # ALERT
        # ========================================================

        top_mag = max_magnitude(
            heavy["assets"]
        )

        if (
            mag_rank(top_mag)
            >= mag_rank(
                self.s.alert_min_magnitude
            )
        ):

            text = format_alert(
                raw,
                event,
                s0.decision,
                "heavy",
                heavy,
                None,
                heavy,
                s2,
            )

            await self.bot.send_alert(
                text
            )

            self.db.update_analysis(
                analysis.id,
                alerted=True,
            )

        # ========================================================
        # DONE
        # ========================================================

        self.db.update_news(
            news_id,
            pipeline_status="done",
        )

        log.info(
            "DONE event#%d "
            "layer=heavy "
            "mag=%s "
            "assets=%s",
            event.id,
            top_mag,
            list(
                heavy["assets"]
            ),
        )
