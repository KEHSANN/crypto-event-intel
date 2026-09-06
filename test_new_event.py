import asyncio
import logging
from datetime import datetime, timezone

from app.config import Settings
from app.db.repository import Database
from app.feedback.prices import PriceClient
from app.pipeline.orchestrator import Pipeline
from app.providers.router import LLMRouter
from app.sources.base import RawNews


class TestBot:
    async def send_alert(self, text: str) -> None:
        print("\n" + "=" * 90)
        print("TELEGRAM ALERT (TEST ONLY)")
        print("=" * 90)
        print(text)
        print("=" * 90 + "\n")


async def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    )

    print("\n" + "=" * 90)
    print("NEW EVENT FULL PIPELINE TEST")
    print("Stage 0 -> Stage 1 -> Stage 2 -> Heavy Analysis")
    print("=" * 90)

    settings = Settings.load()

    print("\nProviders:")
    print(f"  Gemini : {len(settings.gemini_keys)} keys")
    print(f"  Groq   : {len(settings.groq_keys)} keys")
    print(f"  NVIDIA : {len(settings.nvidia_keys)} keys")

    print("\nStage models:")
    for i, model in enumerate(settings.stage_models, 1):
        print(f"  {i}. {model.name}")

    print("\nHeavy fallback chain:")
    for i, model in enumerate(settings.final_models, 1):
        print(f"  {i}. {model.name}")

    print(
        f"\nHeavy threshold: "
        f"{settings.heavy_min_importance}"
    )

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

    # ------------------------------------------------------------
    # A completely different synthetic event
    # ------------------------------------------------------------

    raw = RawNews(
        source="TEST_NEW_EVENT",
        url="https://example.com/crypto-new-event-2026-09-06-001",
        title=(
            "Major Ethereum Layer-2 network announces "
            "unexpected permanent 90% fee reduction"
        ),
        content=(
            "A major Ethereum Layer-2 network announced today "
            "that it will permanently reduce transaction fees by "
            "90 percent after a protocol upgrade. The network "
            "said the change is designed to increase activity, "
            "attract developers and users, and materially improve "
            "the economics of decentralized applications. "
            "The announcement is presented as an immediate "
            "protocol-level change and is not related to an "
            "exchange listing, ETF, regulatory decision, or hack. "
            "Market participants are evaluating whether the lower "
            "fees could increase activity across the Ethereum "
            "ecosystem and affect ETH-related market sentiment."
        ),
        published_at=datetime.now(timezone.utc),
    )

    print("\n" + "=" * 90)
    print("TEST NEWS")
    print("=" * 90)
    print(f"Source : {raw.source}")
    print(f"Title  : {raw.title}")
    print(f"URL    : {raw.url}")
    print("=" * 90)

    try:
        print("\n[RUN] Starting pipeline...\n")

        await pipeline.process(raw)

        print("\n" + "=" * 90)
        print("PIPELINE FINISHED SUCCESSFULLY")
        print("=" * 90)

    except Exception as exc:
        print("\n" + "=" * 90)
        print("PIPELINE FAILED")
        print("=" * 90)
        print(
            f"{type(exc).__name__}: {exc}"
        )
        raise

    finally:
        await router.close()
        await prices.close()

    print("\n" + "=" * 90)
    print("DATABASE STATS")
    print("=" * 90)

    stats = db.stats()

    for key, value in stats.items():
        print(f"{key:12}: {value}")

    print("=" * 90)


if __name__ == "__main__":
    asyncio.run(main())
