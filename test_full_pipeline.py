import asyncio
import logging
from datetime import datetime

from app.config import Settings
from app.db.repository import Database
from app.feedback.prices import PriceClient
from app.pipeline.orchestrator import Pipeline
from app.providers.router import LLMRouter
from app.sources.base import RawNews


class TestBot:
    """
    Bot فیک برای تست.
    Alert واقعاً به Telegram ارسال نمی‌شود.
    """

    async def send_alert(self, text: str) -> None:
        print("\n" + "=" * 80)
        print("TELEGRAM ALERT (TEST ONLY)")
        print("=" * 80)
        print(text)
        print("=" * 80 + "\n")


async def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    )

    print("\n" + "=" * 80)
    print("FULL PIPELINE TEST")
    print("STAGE 0 -> 1 -> 2 -> 3 -> 4 -> 5 -> FINAL")
    print("=" * 80 + "\n")

    settings = Settings.load()

    print("Providers:")
    print("  GEMINI :", len(settings.gemini_keys), "keys")
    print("  GROQ   :", len(settings.groq_keys), "keys")
    print("  NVIDIA :", len(settings.nvidia_keys), "keys")

    print("\nFinal fallback order:")
    for i, model in enumerate(settings.final_models, start=1):
        print(f"  {i}. {model.name}")

    print("\n" + "-" * 80)
    print("Creating database / router / price client...")
    print("-" * 80)

    db = Database(settings.db_url)
    router = LLMRouter(settings)
    prices = PriceClient()
    bot = TestBot()

    pipeline = Pipeline(
        settings=settings,
        db=db,
        router=router,
        bot=bot,
        prices=prices,
    )

    # ------------------------------------------------------------------
    # TEST NEWS
    # ------------------------------------------------------------------
    raw = RawNews(
        source="TEST",
        url="https://example.com/test-crypto-event",
        title="SEC approves a spot Bitcoin ETF for BlackRock",
        content=(
            "The U.S. Securities and Exchange Commission has approved "
            "a spot Bitcoin ETF proposed by BlackRock. The decision marks "
            "a major regulatory development for Bitcoin and digital assets. "
            "The approval allows the fund to begin trading following the "
            "final operational procedures."
        ),
        published_at=datetime.utcnow(),
    )

    print("\n" + "=" * 80)
    print("TEST NEWS")
    print("=" * 80)
    print("Title :", raw.title)
    print("Source:", raw.source)
    print("=" * 80 + "\n")

    # ------------------------------------------------------------------
    # RUN COMPLETE PIPELINE
    # ------------------------------------------------------------------
    try:
        print("[RUN] Starting full pipeline...\n")

        await pipeline.process(raw)

        print("\n" + "=" * 80)
        print("PIPELINE FINISHED")
        print("=" * 80)

    except Exception as e:
        print("\n" + "=" * 80)
        print("PIPELINE FAILED")
        print("=" * 80)
        print(f"{type(e).__name__}: {e}")
        raise

    finally:
        await router.close()
        await prices.close()

    # ------------------------------------------------------------------
    # DATABASE RESULT
    # ------------------------------------------------------------------
    print("\n" + "=" * 80)
    print("DATABASE RESULT")
    print("=" * 80)

    stats = db.stats()

    print(f"News        : {stats['news']}")
    print(f"Events      : {stats['events']}")
    print(f"Duplicates  : {stats['duplicates']}")
    print(f"Updates     : {stats['updates']}")
    print(f"Analyses    : {stats['analyses']}")
    print(f"Critical    : {stats['critical']}")
    print(f"Alerts      : {stats['alerts']}")
    print(f"Predictions : {stats['predictions']}")
    print(f"Outcomes    : {stats['outcomes']}")

    print("=" * 80)


if __name__ == "__main__":
    asyncio.run(main())
