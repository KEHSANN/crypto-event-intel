import os
import asyncio
import httpx
from dotenv import load_dotenv

load_dotenv()

URL = "https://api.groq.com/openai/v1/chat/completions"
MODEL = "qwen/qwen3.6-27b"

keys = []
for i in range(1, 101):
    k = os.getenv(f"GROQ_API_KEY_{i}")
    if k:
        keys.append((f"GROQ_API_KEY_{i}", k))

single = os.getenv("GROQ_API_KEY")
if single:
    keys.append(("GROQ_API_KEY", single))

# حذف کلیدهای تکراری
seen = set()
uniq = []
for name, key in keys:
    if key not in seen:
        seen.add(key)
        uniq.append((name, key))

async def one(name, key, prompt="Reply with exactly JSON: {\"ok\":true}", max_tokens=800):
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }

    body = {
        "model": MODEL,
        "messages": [
            {
                "role": "system",
                "content": "Return valid JSON only."
            },
            {
                "role": "user",
                "content": prompt
            }
        ],
        "temperature": 0.2,
        "max_tokens": max_tokens,
    }

    async with httpx.AsyncClient(timeout=60) as client:
        try:
            r = await client.post(URL, headers=headers, json=body)

            print("\n" + "=" * 70)
            print(f"KEY: {name}")
            print(f"STATUS: {r.status_code}")

            important = [
                "retry-after",
                "x-ratelimit-limit-requests",
                "x-ratelimit-remaining-requests",
                "x-ratelimit-reset-requests",
                "x-ratelimit-limit-tokens",
                "x-ratelimit-remaining-tokens",
                "x-ratelimit-reset-tokens",
            ]

            print("RATE HEADERS:")
            for h in important:
                if h in r.headers:
                    print(f"  {h}: {r.headers[h]}")

            print("RESPONSE:")
            text = r.text[:4000]
            print(text)

        except Exception as e:
            print(f"{name}: EXCEPTION: {type(e).__name__}: {e}")

async def main():
    if not uniq:
        print("NO GROQ KEYS FOUND")
        return

    print(f"FOUND {len(uniq)} UNIQUE GROQ KEY(S)")

    # تست تک‌درخواست، max_tokens=800
    for name, key in uniq:
        await one(name, key, max_tokens=800)

if __name__ == "__main__":
    asyncio.run(main())
