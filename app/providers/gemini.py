from typing import List

import numpy as np

from .base import BaseProvider, ProviderError

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"


class GeminiProvider(BaseProvider):
    name = "gemini"

    async def _chat_once(self, key, model_id, system, user, temperature, max_tokens, json_mode) -> str:
        is_gemma = "gemma" in model_id.lower()
        gen_cfg = {"temperature": temperature, "maxOutputTokens": max_tokens}
        if json_mode and not is_gemma:
            gen_cfg["responseMimeType"] = "application/json"
        body = {
            "contents": [{"role": "user", "parts": [{"text": user if not is_gemma else f"{system}\n\n{user}"}]}],
            "generationConfig": gen_cfg,
        }
        if not is_gemma:
            body["system_instruction"] = {"parts": [{"text": system}]}
        resp = await self.client.post(
            f"{GEMINI_BASE}/models/{model_id}:generateContent",
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            json=body,
        )
        self._raise_for_status(resp, "gemini")
        data = resp.json()
        cands = data.get("candidates") or []
        if not cands:
            raise ProviderError(f"gemini no candidates: {str(data)[:200]}", None, key_related=False)
        parts = cands[0].get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        if not text.strip():
            raise ProviderError("gemini empty text", None, key_related=False)
        return text

    async def embed(self, text: str, model_id: str, dimensions: int = 1536) -> List[float]:
        async def _call(key: str) -> List[float]:
            resp = await self.client.post(
                f"{GEMINI_BASE}/models/{model_id}:embedContent",
                headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                json={
                    "model": f"models/{model_id}",
                    "content": {"parts": [{"text": text}]},
                    "taskType": "SEMANTIC_SIMILARITY",
                    "outputDimensionality": dimensions,
                },
            )
            self._raise_for_status(resp, "gemini-embed")
            values = resp.json().get("embedding", {}).get("values")
            if not values:
                raise ProviderError("gemini embed empty", None, key_related=False)
            v = np.asarray(values, dtype=np.float32)
            n = np.linalg.norm(v)
            return (v / n).tolist() if n else v.tolist()

        vec, _ = await self._with_failover(_call, what="embed")
        return vec
