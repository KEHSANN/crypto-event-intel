import asyncio
import logging
import os
from datetime import timezone
from .base import RawNews
from .rss import RSSSource
from .parallel_search import ParallelSearchSource
from .telegram_source import TelegramChannelSource
log = logging.getLogger(__name__)

class _DurableTelegram(TelegramChannelSource):
    """Persist the cursor ONLY after enqueue, and paginate oldest-first after bootstrap."""
    def __init__(self,settings,db):
        super().__init__(settings.tg_api_id,settings.tg_api_hash,settings.tg_source_channels)
        self.db = db

    async def fetch(self):
        client = await self._ensure_client()
        for ch in self.channels:
            cursor = self.db.source_cursor('tg:'+ch)
            if cursor:
                messages = client.iter_messages(ch,min_id=cursor,reverse=True,limit=None)
                async for msg in messages:
                    yield self._raw(ch,msg)
            else:
                # Bounded initial history only; all subsequent messages are paginated.
                recent = [m async for m in client.iter_messages(ch,limit=100)]
                for msg in reversed(recent):
                    yield self._raw(ch,msg)

    def _raw(self,ch,msg):
        text = (msg.text or '').strip()
        return RawNews('tg:'+ch,f"https://t.me/{ch.lstrip('@')}/{msg.id}",text.split('\n',1)[0][:200],text[:6000],
            msg.date.astimezone(timezone.utc).replace(tzinfo=None) if msg.date else None)

    def ack(self,raw):
        self.db.set_source_cursor(raw.source,int(raw.url.rsplit('/',1)[-1]))

    async def close(self):
        if self._client:
            await self._client.disconnect()

class Ingestor:
    def __init__(self,settings,db,pipeline):
        self.settings,self.db,self.pipeline = settings,db,pipeline
        self._poll_lock = asyncio.Lock()
        # One worker per repo directory. SQL writes/checkpoints assume one event-assignment worker.
        os.makedirs('data',exist_ok=True)
        self._process_lock = open('data/crypto_intel.worker.lock','a+b')
        try:
            if os.name == 'nt':
                import msvcrt
                self._process_lock.write(b'0')
                self._process_lock.flush()
                self._process_lock.seek(0)
                msvcrt.locking(self._process_lock.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(self._process_lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            self._process_lock.close()
            raise RuntimeError('Another ingestion worker is already running in this directory')
        db.recover_batch_jobs()
        self.sources = [RSSSource(settings.rss_feeds)]
        if settings.parallel_enabled:
            self.sources.append(ParallelSearchSource(settings))
        if settings.tg_api_id and settings.tg_api_hash and settings.tg_source_channels:
            self.sources.append(_DurableTelegram(settings,db))

    async def _collect(self,source):
        count = 0
        async def collect():
            nonlocal count
            async for raw in source.fetch():
                # Persist before moving source cursor or waiting for any AI work.
                if self.pipeline.enqueue(raw) is not None:
                    count += 1
                if hasattr(source,'ack'):
                    source.ack(raw)
        try:
            await asyncio.wait_for(collect(),timeout=self.settings.source_timeout_seconds)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning('Source %s deferred: %s',source.name,type(exc).__name__)
        return count

    async def poll_once(self):
        async with self._poll_lock:
            self.pipeline.router.begin_cycle()
            counts = await asyncio.gather(*(self._collect(s) for s in self.sources))
            await self.pipeline.flush_alerts()
            try:
                await asyncio.wait_for(self.pipeline.process_pending(),self.settings.cycle_processing_seconds)
            except asyncio.TimeoutError:
                log.warning('Processing deadline reached; checkpointed work will resume next cycle')
            await self.pipeline.flush_alerts()
            budget = self.pipeline.router.budget
            log.info('Cycle: persisted=%d AI_HTTP_attempts=%d by_kind=%s queue=%s',
                sum(counts),budget.attempts,budget.counts,self.db.batch_stats())
            return sum(counts)

    @staticmethod
    def next_deadline(start,now,interval):
        # Fixed start-to-start cadence; skip missed slots rather than overlapping/catch-up storms.
        return start + (int(max(0,now-start)//interval)+1)*interval

    async def run(self):
        loop = asyncio.get_running_loop()
        while True:
            start = loop.time()
            try:
                await asyncio.wait_for(self.poll_once(),max(1,self.settings.poll_interval-1))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception('Ingestion cycle failed: %s',type(exc).__name__)
            deadline = self.next_deadline(start,loop.time(),self.settings.poll_interval)
            await asyncio.sleep(max(0,deadline-loop.time()))

    async def close(self):
        for source in self.sources:
            try:
                close = getattr(source,'close',None)
                if close:
                    await close()
            except Exception as exc:
                log.warning('Source shutdown: %s',type(exc).__name__)
        self._process_lock.close()
