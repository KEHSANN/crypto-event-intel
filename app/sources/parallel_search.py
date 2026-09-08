"""Bounded Parallel v1 search; excerpts and explicit timestamp uncertainty.

Schema: https://docs.parallel.ai/search/search-migration-guide
Dates: https://docs.parallel.ai/api-reference/search/search
"""
import asyncio
import json
import logging
import time
from datetime import date, datetime, time as day_time, timezone, timedelta
from urllib.parse import urlsplit
import httpx
from .base import NewsSource, RawNews
from .prefilter import canonical_url, domain_blocked
from .rss import _strip_html, parse_timestamp, retry_after_seconds
log = logging.getLogger(__name__)


class ParallelSearchSource(NewsSource):
    name = 'parallel'
    API_URL = 'https://api.parallel.ai/v1/search'
    SEARCH_QUERIES = ['bitcoin ethereum crypto ETF regulation',
        'crypto exchange hack stablecoin depeg', 'central bank sanctions tariffs markets']
    MAX_BYTES = 2_000_000

    def __init__(self, settings=None):
        if settings is None:
            from ..config import Settings
            settings = Settings.load()
        self.s, self.api_key = settings, settings.parallel_api_key
        self.client = httpx.AsyncClient(timeout=min(25, settings.source_timeout_seconds))
        self._cooldown_until = 0.0

    clean = staticmethod(_strip_html)
    parse_date = staticmethod(parse_timestamp)

    def _payload(self, now):
        since = now-timedelta(hours=self.s.max_news_age_hours)
        objective = (
            f'Find individual concrete crypto-market news published since {since.isoformat()}. '
            f'Current UTC time: {now.isoformat()}. Prefer original official announcements '
            'from regulators, central banks, exchanges and protocol security teams, together '
            'with independent factual reporting. Cover ETF decisions and flows, exchange '
            'and security incidents, stablecoins, material regulation, protocol events, '
            'and macro/geopolitical shocks with an explicit plausible crypto-market mechanism. '
            'Include factual excerpts, amounts, actors and any explicitly stated publication '
            'time, plus uncertainty or denials. Do not invent timestamps or treat article '
            'updates as new publication. Exclude homepages, listings, dashboards, sponsored '
            'content, predictions, generic guides and recaps with no new development.')
        return {'mode': 'basic', 'objective': objective, 'search_queries': self.SEARCH_QUERIES,
            'max_chars_total': 48000,
            'advanced_settings': {'source_policy': {'after_date': since.date().isoformat()},
                'max_results': 20, 'excerpt_settings': {'max_chars_per_result': 4000}}}

    async def _request(self, payload):
        for attempt in range(2):
            delay = 1.0
            try:
                async with self.client.stream('POST', self.API_URL,
                    headers={'x-api-key': self.api_key, 'Content-Type': 'application/json'},
                    json=payload) as response:
                    status = response.status_code
                    if status in {408, 429, 500, 502, 503, 504}:
                        delay = retry_after_seconds(response.headers.get('retry-after'))
                        delay = delay if delay is not None else 1.0
                        self._cooldown_until = time.monotonic()+delay
                        if attempt or delay > 4:
                            raise RuntimeError(f'Parallel HTTP {status}; deferred')
                    elif status != 200:
                        raise RuntimeError(f'Parallel HTTP {status}')
                    else:
                        body = bytearray()
                        async for chunk in response.aiter_bytes():
                            body.extend(chunk)
                            if len(body) > self.MAX_BYTES:
                                raise ValueError('Parallel response exceeds 2 MB')
                        data = json.loads(body)
                        if not isinstance(data, dict) or not isinstance(data.get('results'), list):
                            raise ValueError('invalid Parallel result list')
                        if data.get('warnings'):
                            log.warning('Parallel returned search warnings; inspect API configuration')
                        return data['results']
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
                if attempt:
                    raise
            await asyncio.sleep(delay)
        return []

    def _news(self, item, now):
        if not isinstance(item, dict):
            return None
        try:
            url = canonical_url(item.get('url') or '')
        except (ValueError, UnicodeError):
            return None
        host = urlsplit(url).hostname
        if domain_blocked(host, self.s.blocked_domains):
            return None
        title = self.clean(item.get('title'))
        excerpts = item.get('excerpts') or []
        if isinstance(excerpts, str):
            excerpts = [excerpts]
        if not isinstance(excerpts, list):
            return None
        pieces = []
        for part in excerpts:
            if isinstance(part, dict):
                part = part.get('text', '')
            if not isinstance(part, str):
                continue
            cleaned = self.clean(part)
            if cleaned and cleaned not in pieces:
                pieces.append(cleaned)
        content = '\n'.join(pieces)[:12000]
        if not title or not content:
            return None
        since = now-timedelta(hours=self.s.max_news_age_hours)
        upper = now+timedelta(minutes=self.s.future_tolerance_minutes)
        published = parse_timestamp(item.get('published_at')) or parse_timestamp(item.get('publish_date'))
        if published:
            if published < since or published > upper:
                return None
        else:
            try:
                day = date.fromisoformat(item.get('publish_date', ''))
            except (ValueError, TypeError):
                day = None
            if day:
                start = datetime.combine(day, day_time.min)
                if start > upper or start+timedelta(days=1) <= since:
                    return None
                note = (f'[Source metadata: publication date {day.isoformat()}; exact time unknown. '
                        'Freshness within the configured hourly window is NOT verified.]\n')
            else:
                note = '[Source metadata: publication time unknown; freshness is NOT verified.]\n'
            if self.s.require_published_at:
                return None
            content = note+content
        return RawNews(('parallel:'+host.removeprefix('www.'))[:64], url, title, content[:12000], published)

    async def fetch(self):
        if not self.api_key or time.monotonic() < self._cooldown_until:
            return
        now_aware = datetime.now(timezone.utc)
        results = await self._request(self._payload(now_aware))
        now, seen = now_aware.replace(tzinfo=None), set()
        for item in results[:20]:
            raw = self._news(item, now)
            if raw is None:
                continue
            key = (raw.url, raw.title, raw.content)
            if key not in seen:
                seen.add(key)
                yield raw

    async def close(self):
        await self.client.aclose()
