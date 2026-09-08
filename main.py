import asyncio
import logging

from app.config import Settings
from app.db.repository import Database
from app.feedback.observer import Observer
from app.feedback.prices import PriceClient
from app.logger import setup_logging
from app.pipeline.orchestrator import Pipeline
from app.providers.router import LLMRouter
from app.sources.ingestor import Ingestor
from app.telegram.bot import TelegramBot

log = logging.getLogger("main")


async def main() -> None:
    settings = Settings.load()
    setup_logging(settings.log_level)
    settings.validate()

    db = Database(settings.db_url)
    router = LLMRouter(settings)
    prices = PriceClient()
    bot = TelegramBot(settings, db, router)
    pipeline = Pipeline(settings, db, router, bot, prices)
    ingestor = Ingestor(settings, db, pipeline)
    observer = Observer(settings, db, prices)

    await bot.start()
    log.info("System up. Stage models=%d, stage5=%d, final=%d, feeds=%d",
             len(settings.stage_models), len(settings.stage5_models), len(settings.final_models),
             len(settings.rss_feeds))
    tasks = [asyncio.create_task(ingestor.run(), name="ingestor"),
             asyncio.create_task(observer.run(), name="observer")]
    try:
        await asyncio.gather(*tasks)
    except asyncio.CancelledError:
        pass
    finally:
        for t in tasks:
            t.cancel()
        await bot.stop()
        await ingestor.close()
        await router.close()
        await prices.close()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("bye")
