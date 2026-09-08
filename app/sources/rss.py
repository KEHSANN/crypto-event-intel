import asyncio
import calendar
import logging
import re
from datetime import datetime, timezone
from html import unescape
import httpx
import feedparser
from .base import NewsSource, RawNews
log = logging.getLogger(__name__)

def _strip_html(s):
    return re.sub(r'\s+',' ',unescape(re.sub(r'<[^>]+>',' ',s or ''))).strip()

class RSSSource(NewsSource):
    name = 'rss'
    def __init__(self,feeds):
        self.feeds = feeds
        self.client = httpx.AsyncClient(timeout=25.0,follow_redirects=True,
            headers={'User-Agent':'CryptoEventIntel/2.0'})
        self.validators = {}

    async def fetch(self):
        for url in self.feeds:
            try:
                async with self.client.stream('GET',url,headers=self.validators.get(url,{})) as response:
                    if response.status_code == 304:
                        continue
                    if response.status_code >= 400:
                        raise RuntimeError(f'RSS HTTP {response.status_code}')
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > 2_000_000:
                            raise ValueError('RSS feed exceeds 2 MB safety limit')
                    validators = {}
                    if response.headers.get('etag'):
                        validators['If-None-Match'] = response.headers['etag']
                    if response.headers.get('last-modified'):
                        validators['If-Modified-Since'] = response.headers['last-modified']
                parsed = await asyncio.to_thread(feedparser.parse,bytes(body))
                if parsed.bozo and not parsed.entries:
                    raise ValueError('invalid feed')
                source = (parsed.feed.get('title') or url)[:60]
                for entry in parsed.entries:
                    summary = entry.get('summary','') or ''
                    if entry.get('content'):
                        summary = entry['content'][0].get('value',summary)
                    published = None
                    for key in ('published_parsed','updated_parsed'):
                        if entry.get(key):
                            # feedparser tuples are UTC, not host local time.
                            published = datetime.fromtimestamp(calendar.timegm(entry[key]),timezone.utc).replace(tzinfo=None)
                            break
                    title = _strip_html(entry.get('title',''))
                    if title:
                        yield RawNews(source,entry.get('link',''),title,_strip_html(summary)[:6000],published)
                # Commit validators only after every yielded article has been persisted by consumer.
                self.validators[url] = validators
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning('RSS source failure: %s',type(exc).__name__)

    async def close(self):
        await self.client.aclose()
