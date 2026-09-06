import json
import logging
from typing import Dict, List, Tuple

from ..config import Settings
from ..providers.router import LLMRouter, ModelResult
from .consensus import impact_consensus
from .prompts import HEAVY_SYSTEM

log = logging.getLogger(__name__)


class HeavyAnalysis:

    def __init__(
        self,
        settings: Settings,
        router: LLMRouter,
    ):
        self.s = settings
        self.router = router

    @staticmethod
    def build_context(
        article: str,
        event_dump: Dict,
        history: List[Dict],
        related: List[Dict],
        market_ctx: str,
        stage2: Dict,
    ) -> str:

        return (
            "=== ORIGINAL NEWS ===\n"
            f"{article}\n\n"

            "=== CURRENT EVENT STATE ===\n"
            f"{json.dumps(event_dump, ensure_ascii=False, default=str)}\n\n"

            "=== EVENT UPDATE HISTORY ===\n"
            f"{json.dumps(history, ensure_ascii=False, default=str)}\n\n"

            "=== RELATED HISTORICAL EVENTS "
            "WITH REALIZED OUTCOMES ===\n"
            f"{json.dumps(related, ensure_ascii=False, default=str)}\n\n"

            "=== CURRENT MARKET CONTEXT ===\n"
            f"{market_ctx}\n\n"

            "=== STAGE 2 IMPORTANCE ===\n"
            f"{json.dumps(stage2, ensure_ascii=False)}\n\n"

            "Perform the complete heavy analysis."
        )

    async def run(
        self,
        context: str,
    ) -> Tuple[
        Dict,
        List[ModelResult],
    ]:

        specs = [
            spec
            for spec in self.s.final_models
            if self.router.has(
                spec.provider
            )
        ]

        if not specs:

            log.error(
                "Heavy Analysis unavailable: "
                "no configured models"
            )

            return (
                {
                    "assets": {},
                    "verdict_summary": "",
                    "key_risks": [],
                    "models_ok": [],
                    "models_failed": [],
                    "winner": None,
                    "fallback_exhausted": True,
                    "is_critical": False,
                },
                [],
            )

        log.info(
            "HEAVY fallback chain: %s",
            " -> ".join(
                spec.name
                for spec in specs
            ),
        )

        # Sequential failover:
        #
        # Kimi
        #   ↓ fail
        # DeepSeek
        #   ↓ fail
        # Nemotron
        #   ↓ fail
        # GPT-OSS
        #   ↓ fail
        # Gemma

        results = await self.router.ask_final_sequential(
            specs,
            HEAVY_SYSTEM,
            context,
            temperature=0.2,
            max_tokens=2200,
        )

        successful = [
            item
            for item in results
            if item.ok and item.data
        ]

        failed = [
            item
            for item in results
            if not item.ok
        ]

        if not successful:

            log.error(
                "HEAVY fallback exhausted: "
                "all %d models failed",
                len(results),
            )

            return (
                {
                    "assets": {},
                    "verdict_summary": "",
                    "key_risks": [],
                    "models_ok": [],
                    "models_failed": [
                        item.spec.name
                        for item in failed
                    ],
                    "winner": None,
                    "fallback_exhausted": True,
                    "is_critical": False,
                },
                results,
            )

        winner = successful[0]

        data = winner.data or {}

        log.info(
            "HEAVY winner: %s",
            winner.spec.name,
        )

        # اولین مدل موفق خروجی Heavy را تعیین می‌کند.
        consensus = impact_consensus(
            [winner],
            allowed_assets=None,
        )

        risks = data.get(
            "key_risks",
            [],
        ) or []

        if not isinstance(
            risks,
            list,
        ):
            risks = [str(risks)]

        consensus["verdict_summary"] = str(
            data.get(
                "verdict_summary",
                "",
            )
        )[:1500]

        consensus["key_risks"] = [
            str(risk)
            for risk in risks[:6]
        ]

        consensus["models_ok"] = [
            winner.spec.name
        ]

        consensus["models_failed"] = [
            item.spec.name
            for item in failed
        ]

        consensus["winner"] = (
            winner.spec.name
        )

        consensus["fallback_exhausted"] = False

        consensus["is_critical"] = bool(
            data.get(
                "is_critical",
                False,
            )
        )

        consensus["novelty"] = data.get(
            "novelty"
        )

        consensus["cross_check_notes"] = str(
            data.get(
                "cross_check_notes",
                "",
            )
        )[:1200]

        consensus["disagreements"] = [
            {
                "model":
                    winner.spec.name,

                "note": str(
                    data.get(
                        "disagreements_with_pipeline",
                        "none",
                    )
                ),
            }
        ]

        return consensus, results
