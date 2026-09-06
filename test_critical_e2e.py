import asyncio
import json
import time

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

    unique_id = int(time.time())

    # عمداً یک رویداد High/Critical برای عبور از Stage 5 و Final
    raw = RawNews(
        source="CRITICAL_E2E_TEST",
        url=f"https://example.com/critical-e2e-{unique_id}",
        title=(
            "Major Bitcoin exchange suffers confirmed security breach with "
            "large BTC losses"
        ),
        content=(
            "A major cryptocurrency exchange has confirmed a serious security "
            "breach involving a large amount of Bitcoin. The incident may "
            "materially affect market liquidity, exchange solvency risk, "
            "investor confidence, and short-term Bitcoin market sentiment. "
            "The exchange says it is investigating the incident and has "
            "temporarily restricted some withdrawals while assessing losses. "
            "This is a major crypto security incident with direct implications "
            "for BTC and potentially broader digital asset markets."
        ),
        published_at=None,
    )

    print("\n" + "=" * 100)
    print("CRITICAL E2E TEST")
    print("=" * 100)

    print("URL:", raw.url)
    print("TITLE:", raw.title)

    try:
        await pipeline.process(raw)

        print("\n" + "=" * 100)
        print("PIPELINE FINISHED")
        print("=" * 100)

        print("\nDATABASE STATS")
        print(
            json.dumps(
                db.stats(),
                indent=2,
                ensure_ascii=False,
            )
        )

        print("\nPROVIDER STATUS")
        print(
            json.dumps(
                router.status(),
                indent=2,
                ensure_ascii=False,
            )
        )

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
