"""
منبع اختیاری: خواندن کانال‌های تلگرام با Telethon.
فقط وقتی TG_API_ID / TG_API_HASH / TG_SOURCE_CHANNELS تنظیم شده باشد فعال می‌شود.
نصب: pip install telethon
"""
import logging
from datetime import datetime, timezone
from typing import AsyncIterator, List

from .base import NewsSource, RawNews

log = logging.getLogger(__name__)


class TelegramChannelSource(NewsSource):
    name = "telegram"

    def __init__(self, api_id: str, api_hash: str, channels: List[str]):
        self.api_id, self.api_hash, self.channels = int(api_id), api_hash, channels
        self._client = None
        self._last_ids = {}

    async def _ensure_client(self):
        if self._client is None:
            from telethon import TelegramClient  # lazy import
            self._client = TelegramClient("data/tg_source_session", self.api_id, self.api_hash)
            await self._client.start()
        return self._client

    async def fetch(self) -> AsyncIterator[RawNews]:
        try:
            client = await self._ensure_client()
        except Exception as e:  # noqa: BLE001
            log.warning("Telegram source unavailable: %s", e)
            return
        for ch in self.channels:
            try:
                min_id = self._last_ids.get(ch, 0)
                async for msg in client.iter_messages(ch, limit=30, min_id=min_id):
                    if not msg.text:
                        continue
                    self._last_ids[ch] = max(self._last_ids.get(ch, 0), msg.id)
                    text = msg.text.strip()
                    title = text.split("\n", 1)[0][:200]
                    yield RawNews(source=f"tg:{ch}", url=f"https://t.me/{ch.lstrip('@')}/{msg.id}",
                                  title=title, content=text[:6000],
                                  published_at=msg.date.astimezone(timezone.utc).replace(tzinfo=None)
                                  if msg.date else datetime.utcnow())
            except Exception as e:  # noqa: BLE001
                log.warning("Telegram channel %s failed: %s", ch, e)
