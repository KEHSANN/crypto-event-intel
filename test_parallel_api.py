import os
import json
import asyncio

import httpx
from dotenv import load_dotenv


load_dotenv()

API_KEY = os.getenv("PARALLEL_API_KEY")

if not API_KEY:
    raise SystemExit("PARALLEL_API_KEY is not set")


URL = "https://api.parallel.ai/v1/search"


async def main():

    payload = {
        "mode": "fast",

        "objective": (
            "Find the latest important cryptocurrency news "
            "from the last few hours, especially Bitcoin, Ethereum, "
            "crypto regulation, ETFs, exchange hacks, stablecoins, "
            "and major market-moving events."
        ),

        "search_queries": [
            "latest Bitcoin news",
            "latest Ethereum news",
            "crypto regulation latest",
            "crypto exchange hack latest",
            "crypto ETF latest",
        ],

        "advanced_settings": {
            "max_results": 10
        }
    }

    headers = {
        "Content-Type": "application/json",
        "x-api-key": API_KEY,
    }

    async with httpx.AsyncClient(timeout=60) as client:

        response = await client.post(
            URL,
            headers=headers,
            json=payload,
        )

    print("STATUS:", response.status_code)
    print("=" * 80)

    try:
        data = response.json()

        print(
            json.dumps(
                data,
                indent=2,
                ensure_ascii=False
            )
        )

    except Exception:
        print(response.text)


if __name__ == "__main__":
    asyncio.run(main())
