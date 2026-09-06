from typing import Dict, List, Tuple

from ..config import Settings
from ..providers.router import LLMRouter, ModelResult
from .consensus import impact_consensus
from .prompts import STAGE4_SYSTEM


class Stage4:
    def __init__(self, settings: Settings, router: LLMRouter):
        self.s, self.router = settings, router

    async def run(self, article: str, facts_block: str, assets: List[dict], market_ctx: str
                  ) -> Tuple[Dict, List[ModelResult]]:
        asset_lines = "\n".join(f"- {a['asset']} ({a['relation']}, conf {a['confidence']:.2f}): {a['evidence']}"
                                for a in assets)
        user = (f"{article}\n\nEXTRACTED EVENT STATE:\n{facts_block}\n\nAFFECTED ASSETS:\n{asset_lines}\n\n"
                f"CURRENT MARKET CONTEXT:\n{market_ctx}\n\nAnalyze each listed asset.")
        results = await self.router.ask_many_json(self.s.stage_models, STAGE4_SYSTEM, user, max_tokens=1400)
        allowed = [a["asset"] for a in assets]
        return impact_consensus(results, allowed), results
