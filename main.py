import asyncio
import logging

from app.config import Settings
from app.db.bot_repository import BotDatabase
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

    # BotDatabase IS a Database: every pipeline call site is unchanged.
    db = BotDatabase(settings.db_url, settings=settings)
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
    log.info("Bot: enabled=%s admins=%d NORMAL ceiling=importance<=%.1f priority<=%s",
             getattr(bot, "enabled", False), len(settings.telegram_admin_ids),
             settings.bot_normal_max_importance, settings.bot_normal_max_priority)
    tasks = [asyncio.create_task(ingestor.run(), name="ingestor"),
             asyncio.create_task(observer.run(), name="observer")]
    # Real-time / critical Telegram delivery runs as its own durable loop so an
    # alert never waits for a user to open the News section.
    if getattr(bot, "dispatcher", None) is not None:
        tasks.append(asyncio.create_task(bot.dispatcher.run(), name="alert-dispatcher"))
    try:
        await asyncio.gather(*tasks)
    except asyncio.CancelledError:
        pass
    finally:
        for t in tasks:
            t.cancel()
        await bot.stop()
        await router.close()
        await prices.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("bye")
