import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from ..config import ModelSpec, Settings
from ..utils.jsonx import parse_json_loose
from .base import BaseProvider
from .gemini import GeminiProvider
from .key_pool import KeyPool
from .openai_compat import OpenAICompatProvider

log = logging.getLogger(__name__)


@dataclass
class ModelResult:
    spec: ModelSpec
    ok: bool
    data: Optional[Dict[str, Any]] = None
    error: str = ""
    latency_ms: int = 0
    raw: str = ""


class LLMRouter:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.providers: Dict[str, BaseProvider] = {}

        if settings.gemini_keys:
            self.providers["gemini"] = GeminiProvider(
                KeyPool(
                    "gemini",
                    settings.gemini_keys,
                )
            )

        if settings.groq_keys:
            self.providers["groq"] = OpenAICompatProvider(
                "groq",
                "https://api.groq.com/openai/v1",
                KeyPool(
                    "groq",
                    settings.groq_keys,
                ),
                supports_json_mode=True,
                max_concurrency=4,
            )

        if settings.nvidia_keys:
            self.providers["nvidia"] = OpenAICompatProvider(
                "nvidia",
                "https://integrate.api.nvidia.com/v1",
                KeyPool(
                    "nvidia",
                    settings.nvidia_keys,
                ),
                supports_json_mode=False,
                timeout=240.0,
                max_concurrency=3,
            )

        log.info(
            "Providers ready: %s",
            ", ".join(
                f"{k}({len(v.pool)} keys)"
                for k, v in self.providers.items()
            ),
        )

    def has(self, provider: str) -> bool:
        return provider in self.providers

    async def close(self) -> None:
        for provider in self.providers.values():
            await provider.close()

    async def ask_json(
        self,
        spec: ModelSpec,
        system: str,
        user: str,
        *,
        temperature: float = 0.1,
        max_tokens: int = 1200,
    ) -> ModelResult:
        """
        اجرای یک مدل.
        خود provider مسئول failover بین API key های همان provider است.
        """

        provider = self.providers.get(spec.provider)

        if provider is None:
            return ModelResult(
                spec=spec,
                ok=False,
                error=f"provider '{spec.provider}' not configured",
            )

        try:
            response = await provider.chat(
                spec.model_id,
                system,
                user,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=False,
            )

            data = parse_json_loose(response.text)

            if not isinstance(data, dict):
                data = {"items": data}

            return ModelResult(
                spec=spec,
                ok=True,
                data=data,
                latency_ms=response.latency_ms,
                raw=response.text,
            )

        except Exception as e:  # noqa: BLE001
            log.warning(
                "model %s failed: %s",
                spec.name,
                str(e)[:300],
            )

            return ModelResult(
                spec=spec,
                ok=False,
                error=str(e)[:500],
            )

    async def ask_many_json(
        self,
        specs: List[ModelSpec],
        system: str,
        user: str,
        **kwargs,
    ) -> List[ModelResult]:
        """
        برای Stage 1-4 همچنان موازی اجرا می‌شود.
        Final Layer از این تابع استفاده نمی‌کند.
        """

        return list(
            await asyncio.gather(
                *(
                    self.ask_json(
                        spec,
                        system,
                        user,
                        **kwargs,
                    )
                    for spec in specs
                )
            )
        )

    async def ask_final_sequential(
        self,
        specs: List[ModelSpec],
        system: str,
        user: str,
        *,
        temperature: float = 0.2,
        max_tokens: int = 2000,
    ) -> List[ModelResult]:
        """
        Final Layer:
        مدل‌ها دقیقاً به ترتیب اجرا می‌شوند.

        اولین مدل موفق متوقف می‌شود.
        مدل‌های بعدی فقط در صورت شکست اجرا می‌شوند.
        """

        results: List[ModelResult] = []

        for index, spec in enumerate(specs, start=1):

            if not self.has(spec.provider):
                result = ModelResult(
                    spec=spec,
                    ok=False,
                    error=(
                        f"provider '{spec.provider}' "
                        "not configured"
                    ),
                )

                results.append(result)

                log.warning(
                    "Final fallback %d/%d SKIP %s: provider unavailable",
                    index,
                    len(specs),
                    spec.name,
                )

                continue

            log.info(
                "Final fallback %d/%d START: %s",
                index,
                len(specs),
                spec.name,
            )

            result = await self.ask_json(
                spec,
                system,
                user,
                temperature=temperature,
                max_tokens=max_tokens,
            )

            results.append(result)

            if result.ok and result.data:
                log.info(
                    "Final fallback %d/%d SUCCESS: %s",
                    index,
                    len(specs),
                    spec.name,
                )

                # اولین مدل موفق
                break

            log.warning(
                "Final fallback %d/%d FAILED: %s | %s",
                index,
                len(specs),
                spec.name,
                result.error[:300],
            )

        return results

    async def embed(self, text: str) -> List[float]:
        provider = self.providers.get("gemini")

        if not isinstance(provider, GeminiProvider):
            raise RuntimeError(
                "Gemini provider required for embeddings"
            )

        return await provider.embed(
            text,
            self.settings.embed_model,
            self.settings.embed_dim,
        )

    def status(self) -> Dict[str, List[dict]]:
        return {
            name: provider.pool.snapshot()
            for name, provider in self.providers.items()
        }
