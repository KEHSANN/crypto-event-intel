import asyncio
import random
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Optional
import httpx
from .key_pool import KeyExhausted, KeyPool

class BudgetExceeded(RuntimeError):
    pass

@dataclass
class RequestBudget:
    limit: int
    attempts: int = 0
    counts: dict = field(default_factory=dict)

    def take(self, kind):
        # No await: atomic within the single asyncio worker/event loop.
        if self.attempts >= self.limit:
            raise BudgetExceeded('AI HTTP request budget exhausted')
        self.attempts += 1
        self.counts[kind] = self.counts.get(kind,0) + 1

    def reset(self):
        self.attempts = 0
        self.counts.clear()

class ProviderError(Exception):
    def __init__(self, message, status_code=None, key_related=False, retry_after=None):
        super().__init__(message)
        self.status_code, self.key_related, self.retry_after = status_code, key_related, retry_after

@dataclass
class LLMResponse:
    text: str
    model: str
    latency_ms: int
    key_index: int

class BaseProvider:
    name = 'base'
    def __init__(self, pool: KeyPool, timeout=75.0, max_concurrency=2):
        self.pool = pool
        self.client = httpx.AsyncClient(timeout=timeout)
        self.semaphore = asyncio.Semaphore(max_concurrency)
        self.budget = None
        self.max_keys = 3
        self.transient_retries = 1

    async def close(self):
        await self.client.aclose()

    async def _chat_once(self, key, model_id, system, user, temperature, max_tokens, json_mode):
        raise NotImplementedError

    async def _call_with_transient_retry(self, fn, key, *, what, retries=None):
        retries = self.transient_retries if retries is None else retries
        for attempt in range(retries+1):
            try:
                async with self.semaphore:
                    if self.budget:
                        self.budget.take(self.name+(' embedding' if what=='embed' else ' chat'))
                    return await fn(key)
            except (httpx.TimeoutException,httpx.NetworkError,httpx.RemoteProtocolError):
                if attempt == retries:
                    raise
            except ProviderError as exc:
                if not (exc.status_code == 408 or (exc.status_code is not None and 500 <= exc.status_code <= 599)) or attempt == retries:
                    raise
            await asyncio.sleep(min(8.0, 1.5*2**attempt) + random.uniform(0,0.5))

    async def _with_failover(self, fn, *, what, pool=None):
        active_pool = pool if pool is not None else self.pool
        keys = active_pool.available()[:self.max_keys]
        # Never block the ingestion worker waiting for a quota reset.
        if not keys:
            raise KeyExhausted(f'{active_pool.provider}: no key available; retry later')
        last = None
        for ks in keys:
            if not ks.is_available():
                continue
            try:
                result = await self._call_with_transient_retry(fn, ks.key, what=what)
                active_pool.mark_success(ks)
                return result, ks
            except ProviderError as exc:
                last = exc
                if exc.status_code in {401,403,429}:
                    # Do not log response bodies or key fragments.
                    active_pool.mark_failure(ks,exc.status_code,'HTTP '+str(exc.status_code))
                    if exc.status_code == 429 and exc.retry_after is not None:
                        with active_pool._lock:
                            ks.cooldown_until = max(ks.cooldown_until,time.time()+exc.retry_after)
                    continue
                # 400/404/schema errors are not fixed by exhausting every key.
                # Transient server retries also do not spill onto other accounts.
                raise
            except (httpx.TimeoutException,httpx.NetworkError,httpx.RemoteProtocolError):
                raise
        if last:
            raise last
        raise KeyExhausted(f'{active_pool.provider}: no key available')

    async def chat(self, model_id, system, user, *, temperature=0.1, max_tokens=1200, json_mode=True):
        started = time.monotonic()
        async def call(key):
            return await self._chat_once(key,model_id,system,user,temperature,max_tokens,json_mode)
        text, ks = await self._with_failover(call,what=model_id)
        return LLMResponse(text,model_id,int((time.monotonic()-started)*1000),ks.index)

    @staticmethod
    def _raise_for_status(resp, provider):
        if resp.status_code < 400:
            return
        retry = None
        value = resp.headers.get('Retry-After')
        if value:
            try:
                retry = max(0,float(value))
            except ValueError:
                try:
                    at = parsedate_to_datetime(value)
                    if at.tzinfo is None:
                        at = at.replace(tzinfo=timezone.utc)
                    retry = max(0,(at-datetime.now(timezone.utc)).total_seconds())
                except (ValueError,TypeError,OverflowError):
                    pass
        # Error text may contain input content or credentials: status only.
        raise ProviderError(f'{provider} HTTP {resp.status_code}',resp.status_code,
                            resp.status_code in {401,403,429},retry)
