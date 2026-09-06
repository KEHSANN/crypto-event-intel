import asyncio
import logging
import re
from datetime import datetime
from html import unescape
from time import mktime
from typing import AsyncIterator, List

import feedparser

from .base import NewsSource, RawNews

log = logging.getLogger(__name__)
_TAG = re.compile(r"<[^>]+>")


def _strip_html(s: str) -> str:
    return re.sub(r"\s+", " ", unescape(_TAG.sub(" ", s or ""))).strip()


class RSSSource(NewsSource):
    name = "rss"

    def __init__(self, feeds: List[str]):
        self.feeds = feeds

    async def fetch(self) -> AsyncIterator[RawNews]:
        for url in self.feeds:
            try:
                parsed = await asyncio.to_thread(feedparser.parse, url)
            except Exception as e:  # noqa: BLE001
                log.warning("RSS fetch failed %s: %s", url, e)
                continue
            source = (parsed.feed.get("title") or url)[:60]
            for entry in parsed.entries[:40]:
                title = _strip_html(entry.get("title", ""))
                summary = entry.get("summary", "") or ""
                if entry.get("content"):
                    summary = entry["content"][0].get("value", summary)
                content = _strip_html(summary)
                published = None
                for key in ("published_parsed", "updated_parsed"):
                    if entry.get(key):
                        published = datetime.utcfromtimestamp(mktime(entry[key]))
                        break
                if title:
                    yield RawNews(source=source, url=entry.get("link", ""), title=title,
                                  content=content[:6000], published_at=published)
