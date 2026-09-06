import asyncio
import json
from datetime import datetime

from app.config import Settings
from app.providers.router import LLMRouter, ModelSpec
from app.pipeline.prompts import STAGE4_SYSTEM, article_block
from app.utils.text import truncate


async def main():
    settings = Settings.load()

    router = LLMRouter(settings)

    try:
        # ---------------------------------------------------------
        # دقیقاً مشابه Pipeline فعلی
        # ---------------------------------------------------------

        title = "SEC approves a spot Bitcoin ETF for BlackRock"

        content = (
            "The U.S. Securities and Exchange Commission has approved "
            "a spot Bitcoin ETF proposed by BlackRock. The decision marks "
            "a major regulatory development for Bitcoin and digital assets. "
            "The approval allows the fund to begin trading following the "
            "final operational procedures. Market participants expect the "
            "decision to affect Bitcoin liquidity, institutional demand, "
            "and broader cryptocurrency market sentiment."
        )

        source = "TEST"
        published = datetime.utcnow().isoformat()

        # همین چیزی که orchestrator به Stage 1..4 می‌دهد
        article = article_block(
            title,
            truncate(content, 3000),
            source,
            published,
        )

        # شبیه facts_block واقعی Stage 0
        facts = {
            "event_type": "ETF_APPROVAL",
            "entity": "SEC",
            "assets": ["BTC"],
            "action": "approve_etf",
            "target": "BlackRock spot Bitcoin ETF",
            "status": "CONFIRMED",
            "state": {
                "decision": "approved",
                "date": published,
                "amount_usd": None,
                "price": None,
                "percentage": None,
                "count": None,
                "location": "United States",
                "time_reference": "today",
            },
            "key_claims": [
                "SEC approved a spot Bitcoin ETF proposed by BlackRock.",
                "The approval may increase institutional access to Bitcoin.",
                "The ETF can begin trading after final operational procedures.",
            ],
            "summary": (
                "SEC approved BlackRock's spot Bitcoin ETF."
            ),
        }

        facts_block = json.dumps(
            facts,
            ensure_ascii=False,
            default=str,
        )[:2000]

        # خروجی Stage 3 واقعی‌نما
        assets = [
            {
                "asset": "BTC",
                "relation": "DIRECT",
                "confidence": 0.98,
                "evidence": "The event directly concerns a Bitcoin ETF.",
            },
            {
                "asset": "ETH",
                "relation": "INDIRECT",
                "confidence": 0.65,
                "evidence": "Positive regulatory sentiment may spill over.",
            },
            {
                "asset": "SOL",
                "relation": "INDIRECT",
                "confidence": 0.55,
                "evidence": "Broader crypto sentiment may spill over.",
            },
        ]

        asset_lines = "\n".join(
            f"- {a['asset']} ({a['relation']}, "
            f"conf {a['confidence']:.2f}): {a['evidence']}"
            for a in assets
        )

        # همان market context فعلی پروژه
        market_ctx = (
            "BTC: price=110000 24h_change=+1.20% "
            "24h_volume_usd=4.2e10\n"
            "ETH: price=4200 24h_change=+0.80% "
            "24h_volume_usd=2.1e10\n"
            "SOL: price=210 24h_change=+1.50% "
            "24h_volume_usd=4.5e09"
        )

        # دقیقاً مشابه Stage4.run()
        user = (
            f"{article}\n\n"
            f"EXTRACTED EVENT STATE:\n{facts_block}\n\n"
            f"AFFECTED ASSETS:\n{asset_lines}\n\n"
            f"CURRENT MARKET CONTEXT:\n{market_ctx}\n\n"
            f"Analyze each listed asset."
        )

        model = ModelSpec(
            provider="groq",
            model_id="qwen/qwen3.6-27b",
        )

        print("\n" + "=" * 80)
        print("QWEN DIRECT STAGE-4 TEST")
        print("=" * 80)

        print("\nModel:")
        print(model.name)

        print("\nSystem prompt chars:")
        print(len(STAGE4_SYSTEM))

        print("\nUser prompt chars:")
        print(len(user))

        print("\nTotal prompt chars:")
        print(len(STAGE4_SYSTEM) + len(user))

        # تقریب تقریبی، فقط برای فهم اندازه
        approx_tokens = (
            len(STAGE4_SYSTEM) + len(user)
        ) / 4

        print("\nApprox tokens (~chars/4):")
        print(f"{approx_tokens:.0f}")

        print("\n" + "-" * 80)
        print("Sending request...")
        print("-" * 80)

        result = await router.ask_json(
            model,
            STAGE4_SYSTEM,
            user,
            temperature=0.1,
            max_tokens=1400,
        )

        print("\n" + "=" * 80)
        print("RESULT")
        print("=" * 80)

        print("OK:", result.ok)
        print("Latency:", result.latency_ms, "ms")

        if result.ok:
            print("\nResponse:")
            print(json.dumps(
                result.data,
                ensure_ascii=False,
                indent=2,
            ))
        else:
            print("\nERROR:")
            print(result.error)

        print("\n" + "=" * 80)

    finally:
        await router.close()


if __name__ == "__main__":
    asyncio.run(main())
