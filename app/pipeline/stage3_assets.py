from typing import Dict, List, Tuple

from ..config import Settings
from ..providers.router import LLMRouter, ModelResult
from .consensus import stage3_consensus
from .prompts import STAGE3_SYSTEM


class Stage3:
    def __init__(self, settings: Settings, router: LLMRouter):
        self.s, self.router = settings, router

    async def run(self, article: str, facts_block: str) -> Tuple[Dict, List[ModelResult]]:
        user = f"{article}\n\nEXTRACTED EVENT STATE:\n{facts_block}"
        results = await self.router.ask_many_json(self.s.stage_models, STAGE3_SYSTEM, user, max_tokens=1600)
        return stage3_consensus(results), results
