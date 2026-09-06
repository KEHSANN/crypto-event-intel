from typing import Dict, List, Tuple

from ..config import Settings
from ..providers.router import LLMRouter, ModelResult
from .consensus import stage1_consensus
from .prompts import STAGE1_SYSTEM


class Stage1:
    def __init__(self, settings: Settings, router: LLMRouter):
        self.s, self.router = settings, router

    async def run(self, article: str) -> Tuple[Dict, List[ModelResult]]:
        results = await self.router.ask_many_json(self.s.stage_models, STAGE1_SYSTEM, article, max_tokens=1000)
        return stage1_consensus(results, self.s.stage1_remove_votes), results
