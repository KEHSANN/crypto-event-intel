"""One Parallel search per ingestion cycle. Excerpts avoid per-result scraping storms."""
import re
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from html import unescape
import httpx
from .base import NewsSource, RawNews

class ParallelSearchSource(NewsSource):
    name = 'parallel'
    API_URL = 'https://api.parallel.ai/v1/search'
    SEARCH_QUERIES = ['breaking bitcoin ethereum crypto news', 'SEC crypto ETF regulation announcement',
        'crypto exchange hack exploit stablecoin depeg', 'Federal Reserve inflation rates liquidity announcement',
        'geopolitical escalation sanctions tariff oil shock financial markets']

    def __init__(self,settings=None):
        if settings is None:
            from ..config import Settings
            settings = Settings.load()
        self.s = settings
        self.api_key = settings.parallel_api_key
        self.client = httpx.AsyncClient(timeout=settings.source_timeout_seconds)

    @staticmethod
    def clean(value):
        return re.sub(r'\s+',' ',unescape(re.sub(r'<[^>]*>',' ',str(value or '')))).strip()

    @staticmethod
    def parse_date(value):
        if not value:
            return None
        try:
            date = datetime.fromisoformat(str(value).replace('Z','+00:00'))
        except ValueError:
            try:
                date = parsedate_to_datetime(str(value))
            except (ValueError,TypeError):
                return None
        if date.tzinfo:
            date = date.astimezone(timezone.utc).replace(tzinfo=None)
        return date

    async def fetch(self):
        if not self.api_key:
            return
        now = datetime.now(timezone.utc)
        since = now-timedelta(hours=self.s.max_news_age_hours)
        objective = (f'Find individual newly published concrete crypto market events since {since.isoformat()}; '
            f'current UTC time is {now.isoformat()}. Include official announcements, ETF decisions, '
            'security/exchange incidents, material regulatory, macro and geopolitical shocks that plausibly '
            'affect crypto markets. Prefer original sources and factual excerpts. No homepages, '
            'price dashboards, generic guides, predictions, sponsored articles or routine recaps. '
            'Return publication timestamps when available. Include only specific new developments.')
        response = await self.client.post(self.API_URL,headers={'x-api-key':self.api_key},
            json={'mode':'fast','objective':objective,'search_queries':self.SEARCH_QUERIES})
        if response.status_code >= 400:
            raise RuntimeError(f'Parallel HTTP {response.status_code}')
        results = response.json().get('results',[])
        if not isinstance(results,list):
            raise ValueError('invalid Parallel result list')
        # No URL-only dedup here: changed text at the same URL must reach the durable hash check.
        for item in results:
            if not isinstance(item,dict):
                continue
            excerpts = item.get('excerpts',[])
            if isinstance(excerpts,list):
                excerpt = ' '.join(str(x.get('text','')) if isinstance(x,dict) else str(x) for x in excerpts)
            else:
                excerpt = str(excerpts or '')
            yield RawNews('parallel',str(item.get('url') or ''),self.clean(item.get('title')),
                self.clean(excerpt)[:12000],self.parse_date(item.get('publish_date') or item.get('published_at')))

    async def close(self):
        await self.client.aclose()
