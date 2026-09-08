"""Concurrent RSS/Atom ingestion with consumer-committed HTTP validators."""
import asyncio
import calendar
import logging
import math
import re
import time
from collections import deque
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urljoin
import feedparser
import httpx
from .base import NewsSource, RawNews
log = logging.getLogger(__name__)


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.hidden = [], []

    def handle_starttag(self, tag, attrs):
        if tag in {'script', 'style', 'noscript'}:
            self.hidden.append(tag)
        if not self.hidden and tag in {'p', 'div', 'br', 'li', 'h1', 'h2'}:
            self.parts.append(' ')

    def handle_endtag(self, tag):
        if self.hidden and tag == self.hidden[-1]:
            self.hidden.pop()
        if not self.hidden:
            self.parts.append(' ')

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _strip_html(value):
    parser = _Text()
    parser.feed(value if isinstance(value, str) else '')
    parser.close()
    return re.sub(r'\s+', ' ', ''.join(parser.parts)).strip()


def parse_timestamp(value):
    """Return an exact UTC instant or None, never manufacture a midnight time."""
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    if re.fullmatch(r'\d{4}-?\d{2}-?\d{2}', value):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        try:
            stamp = parsedate_to_datetime(value)
        except (ValueError, TypeError, OverflowError):
            return None
    if stamp.tzinfo is None:
        return None
    try:
        return stamp.astimezone(timezone.utc).replace(tzinfo=None)
    except (ValueError, OverflowError):
        return None


def retry_after_seconds(value, now=None):
    if not value:
        return None
    try:
        delay = float(value)
    except (ValueError, TypeError):
        stamp = parse_timestamp(value)
        if stamp is None:
            return None
        now = now or datetime.now(timezone.utc).replace(tzinfo=None)
        if now.tzinfo:
            now = now.astimezone(timezone.utc).replace(tzinfo=None)
        delay = (stamp-now).total_seconds()
    return max(0.0, delay) if math.isfinite(delay) else None


class RSSSource(NewsSource):
    name = 'rss'
    MAX_BYTES = 2_000_000
    CONCURRENCY = 4
    FEED_DEADLINE = 32

    def __init__(self, feeds):
        self.feeds = list(dict.fromkeys(feeds))
        self.client = httpx.AsyncClient(timeout=12.0, follow_redirects=True,
            headers={'User-Agent': 'CryptoEventIntel/2.1',
                     'Accept': 'application/rss+xml, application/atom+xml, application/xml, text/xml'})
        self.validators, self._cooldown = {}, {}
        self._rotation = 0

    async def _download(self, url):
        for attempt in range(2):
            delay = 1.0
            try:
                async with self.client.stream('GET', url, headers=self.validators.get(url, {})) as response:
                    status = response.status_code
                    if status == 304:
                        return None
                    if status in {408, 429, 500, 502, 503, 504}:
                        delay = retry_after_seconds(response.headers.get('retry-after'))
                        delay = delay if delay is not None else 1.0
                        self._cooldown[url] = time.monotonic()+delay
                        if attempt or delay > 4:
                            raise RuntimeError(f'RSS HTTP {status}; deferred')
                    elif status != 200:
                        raise RuntimeError(f'RSS HTTP {status}')
                    else:
                        body = bytearray()
                        async for chunk in response.aiter_bytes():
                            body.extend(chunk)
                            if len(body) > self.MAX_BYTES:
                                raise ValueError('RSS feed exceeds 2 MB')
                        validators = {}
                        for header, conditional in [('etag', 'If-None-Match'), ('last-modified', 'If-Modified-Since')]:
                            if response.headers.get(header):
                                validators[conditional] = response.headers[header]
                        return bytes(body), validators, str(response.url)
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
                if attempt:
                    raise
            await asyncio.sleep(delay)
        return None

    @staticmethod
    def _entry(entry, source, feed_url):
        title = _strip_html(entry.get('title', ''))
        if not title:
            return None
        parts = [entry.get('summary', '')]
        content = entry.get('content') or []
        if isinstance(content, list):
            parts.extend(v.get('value', '') for v in content if isinstance(v, dict))
        text = max((_strip_html(p) for p in parts), key=len, default='')
        published = None
        # Membership guards feedparser's backwards-compatible updated aliases.
        if 'published' in entry:
            published = parse_timestamp(entry.get('published'))
        if published is None and 'published_parsed' in entry:
            raw_date = entry.get('published', '')
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', str(raw_date).strip()):
                try:
                    if entry['published_parsed']:
                        published = datetime.fromtimestamp(calendar.timegm(entry['published_parsed']),
                            timezone.utc).replace(tzinfo=None)
                except (ValueError, TypeError, OverflowError, OSError):
                    pass
        link = entry.get('link') or ''
        if not link:
            for alternative in entry.get('links', []) or []:
                if isinstance(alternative, dict) and alternative.get('rel', 'alternate') == 'alternate':
                    link = alternative.get('href') or ''
                    if link:
                        break
        return RawNews(source, urljoin(feed_url, str(link)) if link else '', title, text[:12000], published)

    async def fetch(self):
        if not self.feeds:
            return
        offset = self._rotation % len(self.feeds)
        self._rotation += 1
        pending = deque(self.feeds[offset:]+self.feeds[:offset])
        output = asyncio.Queue(maxsize=16)

        async def read_feed(url):
            downloaded = await self._download(url)
            if downloaded is None:
                return
            body, validators, final_url = downloaded
            parsed = await asyncio.to_thread(feedparser.parse, body)
            if not parsed.get('version') or (parsed.get('bozo') and not parsed.entries):
                raise ValueError('invalid RSS/Atom feed')
            source = _strip_html(parsed.feed.get('title') or url)[:60]
            for entry in parsed.entries:
                try:
                    raw = self._entry(entry, source, final_url)
                except (ValueError, TypeError, AttributeError):
                    log.warning('RSS malformed entry skipped')
                    continue
                if raw is not None:
                    await output.put(('item', url, raw))
            await output.put(('commit', url, validators))

        async def worker():
            while pending:
                url = pending.popleft()
                if self._cooldown.get(url, 0) > time.monotonic():
                    continue
                try:
                    await asyncio.wait_for(read_feed(url), self.FEED_DEADLINE)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    log.warning('RSS feed deferred: %s', type(exc).__name__)
            await output.put(('done', '', None))

        tasks = [asyncio.create_task(worker()) for _ in range(min(self.CONCURRENCY, len(pending)))]
        done = 0
        try:
            while done < len(tasks):
                kind, url, value = await output.get()
                if kind == 'item':
                    yield value
                elif kind == 'commit':
                    # Resumption acknowledges that the consumer persisted earlier items.
                    self.validators[url] = value
                else:
                    done += 1
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def close(self):
        await self.client.aclose()
