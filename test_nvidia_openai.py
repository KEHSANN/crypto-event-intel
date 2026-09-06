import os

from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

api_key = os.getenv("NVIDIA_API_KEY_1") or os.getenv("NVIDIA_API_KEY")

if not api_key:
    raise SystemExit("NVIDIA API key not found in .env")

client = OpenAI(
    base_url="https://integrate.api.nvidia.com/v1",
    api_key=api_key,
    timeout=300.0,
)

completion = client.chat.completions.create(
    model="deepseek-ai/deepseek-v4-pro-0813",
    messages=[
        {
            "role": "user",
            "content": "Reply with exactly: OK"
        }
    ],
    temperature=0,
    top_p=0.95,
    max_tokens=100,
    stream=False,
)

print("SUCCESS")
print(completion.choices[0].message.content)
