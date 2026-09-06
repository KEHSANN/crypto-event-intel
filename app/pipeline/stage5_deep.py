import json
from typing import Dict, List, Tuple

from ..config import Settings
from ..providers.router import LLMRouter, ModelResult
from .consensus import impact_consensus, mag_rank, max_magnitude, min_agreement
from .prompts import STAGE5_SYSTEM


class Stage5:
    def __init__(self, settings: Settings, router: LLMRouter):
        self.s, self.router = settings, router

    def should_run(self, event_type: str, stage2: Dict, stage4: Dict) -> Tuple[bool, str]:
        assets = stage4.get("assets", {})
        if not assets:
            return False, "no assets"
        if mag_rank(max_magnitude(assets)) >= mag_rank("HIGH"):
            return True, "high magnitude"
        if min_agreement(assets) < 0.6:
            return True, "low model agreement"
        if event_type.upper() in self.s.critical_event_types:
            return True, f"critical event type {event_type}"
        if stage2.get("importance", 0) >= 8:
            return True, "high importance"
        return False, "routine"

    @staticmethod
    def build_context(article: str, event_dump: Dict, history: List[Dict], related: List[Dict],
                      market_ctx: str, stage2: Dict, stage3: Dict, stage4: Dict) -> str:
        return (
            f"=== NEWS ===\n{article}\n\n"
            f"=== EVENT STATE ===\n{json.dumps(event_dump, ensure_ascii=False, default=str)}\n\n"
            f"=== EVENT UPDATE HISTORY (latest first) ===\n{json.dumps(history, ensure_ascii=False, default=str)}\n\n"
            f"=== RELATED HISTORICAL EVENTS WITH REALIZED OUTCOMES ===\n"
            f"{json.dumps(related, ensure_ascii=False, default=str)}\n\n"
            f"=== MARKET CONTEXT ===\n{market_ctx}\n\n"
            f"=== STAGE 2 (market significance) ===\n{json.dumps(stage2, ensure_ascii=False)}\n\n"
            f"=== STAGE 3 (affected assets) ===\n{json.dumps(stage3.get('assets', []), ensure_ascii=False)}\n\n"
            f"=== STAGE 4 CONSENSUS + PER-MODEL VOTES ===\n{json.dumps(stage4.get('assets', {}), ensure_ascii=False)}\n"
        )

    async def run(self, context: str, allowed_assets: List[str]) -> Tuple[Dict, List[ModelResult]]:
        results = await self.router.ask_many_json(self.s.stage5_models, STAGE5_SYSTEM, context,
                                                  max_tokens=1800, temperature=0.2)
        cons = impact_consensus(results, allowed_assets)
        oks = [r for r in results if r.ok and r.data]
        cons["is_critical"] = any(bool(r.data.get("is_critical")) for r in oks)
        cons["novelty"] = [r.data.get("novelty") for r in oks]
        cons["cross_check_notes"] = " | ".join(str(r.data.get("cross_check_notes", "")) for r in oks)[:1200]
        cons["key_risks"] = sorted({k for r in oks for k in (r.data.get("key_risks") or []) if isinstance(k, str)})[:6]
        return cons, results
