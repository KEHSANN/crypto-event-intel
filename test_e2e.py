import asyncio
import json

from app.config import Settings
from app.db.repository import Database
from app.feedback.prices import PriceClient
from app.pipeline.orchestrator import Pipeline
from app.providers.router import LLMRouter
from app.sources.base import RawNews


class DummyBot:
    async def send_alert(self, text: str):
        print("\n" + "=" * 100)
        print("TELEGRAM ALERT")
        print("=" * 100)
        print(text)
        print("=" * 100)


async def main():
    settings = Settings.load()

    db = Database(settings.db_url)
    router = LLMRouter(settings)
    prices = PriceClient()
    bot = DummyBot()

    pipeline = Pipeline(
        settings=settings,
        db=db,
        router=router,
        bot=bot,
        prices=prices,
    )

    raw = RawNews(
        source="E2E_GLOBAL_TEST",
        url="https://example.com/e2e-global-test-2026-09-05-01",
        title=(
            "Major Bitcoin spot ETF records exceptional institutional inflows "
            "as crypto market liquidity strengthens"
        ),
        content=(
            "A major Bitcoin spot exchange-traded fund recorded unusually strong "
            "institutional net inflows during the latest reporting period. "
            "The development increases institutional exposure to Bitcoin and may "
            "materially affect spot demand, liquidity, and short-term market "
            "sentiment. Crypto traders are monitoring whether continued ETF flows "
            "could influence BTC price action over the next several hours. "
            "The event is directly related to Bitcoin, institutional crypto flows, "
            "and the digital asset market."
        ),
        published_at=None,
    )

    print("\n" + "=" * 100)
    print("CRYPTO EVENT INTELLIGENCE — FULL SYSTEM TEST")
    print("=" * 100)

    print("\nINPUT")
    print("Source :", raw.source)
    print("Title  :", raw.title)
    print("URL    :", raw.url)

    try:
        await pipeline.process(raw)

        print("\n" + "=" * 100)
        print("PIPELINE FINISHED")
        print("=" * 100)

        stats = db.stats()

        print("\nDATABASE STATS")
        print(json.dumps(stats, indent=2, ensure_ascii=False))

        print("\nMODEL CONFIGURATION")
        print("STAGE0 :", settings.stage0_fact_model.name)
        print("STAGE  :", [m.name for m in settings.stage_models])
        print("STAGE5 :", [m.name for m in settings.stage5_models])
        print("FINAL  :", [m.name for m in settings.final_models])

        print("\nPROVIDER STATUS")
        print(json.dumps(router.status(), indent=2, ensure_ascii=False))

        print("\nRESULT CHECKS")
        print("News       :", stats["news"])
        print("Events     :", stats["events"])
        print("Analyses   :", stats["analyses"])
        print("Alerts     :", stats["alerts"])
        print("Predictions:", stats["predictions"])
        print("Outcomes   :", stats["outcomes"])

    except Exception as e:
        print("\n" + "=" * 100)
        print("PIPELINE FAILED")
        print("=" * 100)
        print(type(e).__name__, str(e))
        raise

    finally:
        await router.close()
        await prices.close()


if __name__ == "__main__":
    asyncio.run(main())
