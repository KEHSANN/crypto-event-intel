import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Optional

import httpx

from .key_pool import KeyExhausted, KeyPool, KeyStatus

log = logging.getLogger(__name__)


class ProviderError(Exception):
    def __init__(self, message: str, status_code: Optional[int] = None, key_related: bool = True):
        super().__init__(message)
        self.status_code = status_code
        self.key_related = key_related   # اگر False باشد، عوض‌کردن کلید کمکی نمی‌کند


@dataclass
class LLMResponse:
    text: str
    model: str
    latency_ms: int
    key_index: int


class BaseProvider:
    name: str = "base"

    def __init__(self, pool: KeyPool, timeout: float = 90.0, max_concurrency: int = 6):
        self.pool = pool
        self.client = httpx.AsyncClient(timeout=timeout)
        self.semaphore = asyncio.Semaphore(max_concurrency)

    async def close(self) -> None:
        await self.client.aclose()

    # ---- به‌وسیله زیرکلاس پیاده می‌شود ----
    async def _chat_once(self, key: str, model_id: str, system: str, user: str,
                         temperature: float, max_tokens: int, json_mode: bool) -> str:
        raise NotImplementedError

    # ---- failover عمومی روی کلیدها ----
    async def _with_failover(self, fn, *, what: str):
        """
        fn(key: str) -> result
        روی کلیدهای سالم به ترتیب اولویت اجرا می‌کند؛ روی خطاهای مربوط به کلید (429/401/403/5xx/network)
        کلید بعدی را امتحان می‌کند.
        """
        attempts = 0
        while attempts < 2:
            attempts += 1
            keys = self.pool.available()
            if not keys:
                wait = self.pool.seconds_until_next_available()
                if wait <= 20:
                    log.info("[%s] all keys cooling down, waiting %.0fs", self.name, wait)
                    await asyncio.sleep(wait + 0.5)
                    continue
                raise KeyExhausted(f"[{self.name}] all {len(self.pool)} keys unavailable ({what})")
            last_err: Optional[Exception] = None
            for ks in keys:
                try:
                    async with self.semaphore:
                        result = await fn(ks.key)
                    self.pool.mark_success(ks)
                    return result, ks
                except ProviderError as e:
                    last_err = e
                    if not e.key_related:
                        raise
                    self.pool.mark_failure(ks, e.status_code, str(e))
                except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as e:
                    last_err = e
                    self.pool.mark_failure(ks, None, f"network: {e}")
            if last_err and attempts >= 2:
                raise KeyExhausted(f"[{self.name}] every key failed ({what}): {last_err}")
        raise KeyExhausted(f"[{self.name}] no key available ({what})")

    async def chat(self, model_id: str, system: str, user: str, *, temperature: float = 0.1,
                   max_tokens: int = 1200, json_mode: bool = True) -> LLMResponse:
        t0 = time.time()

        async def _call(key: str) -> str:
            return await self._chat_once(key, model_id, system, user, temperature, max_tokens, json_mode)

        text, ks = await self._with_failover(_call, what=model_id)
        return LLMResponse(text=text, model=model_id, latency_ms=int((time.time() - t0) * 1000), key_index=ks.index)

    @staticmethod
    def _raise_for_status(resp: httpx.Response, provider: str) -> None:
        if resp.status_code < 400:
            return
        body = resp.text[:300]
        key_related = resp.status_code in (401, 403, 429) or resp.status_code >= 500
        raise ProviderError(f"{provider} HTTP {resp.status_code}: {body}", resp.status_code, key_related)
