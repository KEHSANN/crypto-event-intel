from typing import Dict, List, Tuple

from ..config import Settings
from ..providers.router import LLMRouter, ModelResult
from .consensus import stage2_consensus
from .prompts import STAGE2_SYSTEM


class Stage2:
    def __init__(self, settings: Settings, router: LLMRouter):
        self.s, self.router = settings, router

    async def run(self, article: str, facts_block: str) -> Tuple[Dict, List[ModelResult]]:
        user = f"{article}\n\nEXTRACTED EVENT STATE:\n{facts_block}"
        results = await self.router.ask_many_json(self.s.stage_models, STAGE2_SYSTEM, user, max_tokens=1050)
        return stage2_consensus(results, self.s.stage2_min_yes), results
