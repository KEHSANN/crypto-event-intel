import json
import logging
from typing import Dict, List, Tuple

from ..config import Settings
from ..providers.router import LLMRouter, ModelResult
from .consensus import impact_consensus
from .prompts import FINAL_SYSTEM

log = logging.getLogger(__name__)


class FinalLayer:
    def __init__(
        self,
        settings: Settings,
        router: LLMRouter,
    ):
        self.s = settings
        self.router = router

    def available(self) -> bool:
        """
        حداقل یک provider از Final Layer باید در دسترس باشد.
        """
        return any(
            self.router.has(spec.provider)
            for spec in self.s.final_models
        )

    async def run(
        self,
        stage5_context: str,
        stage5: Dict,
        allowed_assets: List[str],
    ) -> Tuple[Dict, List[ModelResult]]:

        s5 = {
            key: value
            for key, value in stage5.items()
            if key != "responding"
        }

        context = (
            f"{stage5_context}\n"
            f"=== STAGE 5 DEEP ANALYSIS ===\n"
            f"{json.dumps(s5, ensure_ascii=False)}\n"
        )

        # ترتیب FINAL_MODELS دقیقاً از config حفظ می‌شود.
        specs = [
            spec
            for spec in self.s.final_models
            if self.router.has(spec.provider)
        ]

        if not specs:
            log.warning(
                "Final layer unavailable: no configured providers"
            )

            return {
                "assets": {},
                "verdict_summary": "",
                "key_risks": [],
                "disagreements": [],
                "models_ok": [],
                "models_failed": [],
                "fallback_exhausted": True,
            }, []

        log.info(
            "FINAL sequential fallback chain: %s",
            " -> ".join(spec.name for spec in specs),
        )

        # ترتیب:
        # Kimi K3
        #   ↓ fail
        # DeepSeek
        #   ↓ fail
        # Nemotron
        #   ↓ fail
        # GPT-OSS
        #   ↓ fail
        # Gemma
        #
        # اولین مدل موفق برنده می‌شود.

        results = await self.router.ask_final_sequential(
            specs,
            FINAL_SYSTEM,
            context,
            max_tokens=2000,
            temperature=0.2,
        )

        successful = [
            result
            for result in results
            if result.ok and result.data
        ]

        failed = [
            result
            for result in results
            if not result.ok
        ]

        # اگر هیچ مدلی جواب نداد
        if not successful:
            log.error(
                "FINAL fallback exhausted: all %d models failed",
                len(results),
            )

            return {
                "assets": {},
                "verdict_summary": "",
                "key_risks": [],
                "disagreements": [],
                "models_ok": [],
                "models_failed": [
                    result.spec.name
                    for result in failed
                ],
                "fallback_exhausted": True,
            }, results

        # فقط اولین مدل موفق، مدل نهایی است.
        winner = successful[0]

        log.info(
            "FINAL winner: %s",
            winner.spec.name,
        )

        # Consensus روی فقط winner انجام می‌شود.
        cons = impact_consensus(
            [winner],
            allowed_assets,
        )

        data = winner.data or {}

        verdict = str(
            data.get(
                "verdict_summary",
                "",
            )
        )

        risks = data.get(
            "key_risks",
            [],
        ) or []

        if not isinstance(risks, list):
            risks = [str(risks)]

        disagreements = [
            {
                "model": winner.spec.name,
                "note": str(
                    data.get(
                        "disagreements_with_pipeline",
                        "",
                    )
                ),
            }
        ]

        cons["verdict_summary"] = verdict[:1500]

        cons["key_risks"] = [
            str(r)
            for r in risks[:6]
            if isinstance(r, (str, int, float))
        ]

        cons["disagreements"] = disagreements

        cons["models_ok"] = [
            winner.spec.name,
        ]

        cons["models_failed"] = [
            result.spec.name
            for result in failed
        ]

        cons["winner"] = winner.spec.name

        cons["fallback_exhausted"] = False

        log.info(
            "Final layer completed with %s "
            "(attempts=%d, failed_before_success=%d)",
            winner.spec.name,
            len(results),
            max(0, len(results) - 1),
        )

        return cons, results
