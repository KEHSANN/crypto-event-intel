import asyncio
import logging
from typing import List

from ..config import Settings
from ..db.repository import Database
from ..utils.text import clean_url, exact_hash
from .base import NewsSource, RawNews
from .rss import RSSSource
from .telegram_source import TelegramChannelSource

log = logging.getLogger(__name__)


class Ingestor:
    def __init__(self, settings: Settings, db: Database, pipeline):
        self.settings = settings
        self.db = db
        self.pipeline = pipeline
        self.sources: List[NewsSource] = [RSSSource(settings.rss_feeds)]
        if settings.tg_api_id and settings.tg_api_hash and settings.tg_source_channels:
            self.sources.append(TelegramChannelSource(settings.tg_api_id, settings.tg_api_hash,
                                                      settings.tg_source_channels))
        self._sem = asyncio.Semaphore(settings.pipeline_concurrency)

    async def _handle(self, raw: RawNews) -> None:
        async with self._sem:
            try:
                await self.pipeline.process(raw)
            except Exception as e:  # noqa: BLE001
                log.exception("pipeline failed for '%s': %s", raw.title[:60], e)

    async def poll_once(self) -> int:
        new_items: List[RawNews] = []
        for src in self.sources:
            async for raw in src.fetch():
                raw.url = clean_url(raw.url)
                if self.db.news_exists(raw.url, exact_hash(raw.title, raw.content)):
                    continue   # قبلاً دیده شده — صفر هزینه
                new_items.append(raw)
        if new_items:
            log.info("Ingestor: %d new items", len(new_items))
            await asyncio.gather(*(self._handle(r) for r in new_items))
        return len(new_items)

    async def run(self) -> None:
        while True:
            try:
                await self.poll_once()
            except Exception as e:  # noqa: BLE001
                log.exception("Ingestor loop error: %s", e)
            await asyncio.sleep(self.settings.poll_interval)
