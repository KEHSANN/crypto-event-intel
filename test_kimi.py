import requests

invoke_url = "https://integrate.api.nvidia.com/v1/chat/completions"
stream = True

api_key = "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"

headers = {
    "Authorization": f"Bearer {api_key}",
    "Accept": "text/event-stream" if stream else "application/json",
}

payload = {
  "messages": [
    {
      "role": "user",
      "content": [
        {
          "type": "text",
          "text": "What is in this image? Also, confirm you are online."
        },
        {
          "type": "image_url",
          "image_url": {
            "url": "https://assets.ngc.nvidia.com/products/api-catalog/phi-3-5-vision/example1b.jpg"
          }
        }
      ]
    }
  ],
  "model": "moonshotai/kimi-k3",
  "max_tokens": 16384,
  "seed": 0,
  "stream": stream,
  "temperature": 1,
  "reasoning_effort": "max"
}

print("⏳ Sending Streaming Request to NVIDIA (Moonshot Kimi-k3)...")

try:
    response = requests.post(invoke_url, headers=headers, json=payload, stream=stream, timeout=120)
    
    if response.status_code != 200:
        print(f"\n❌ HTTP ERROR {response.status_code}:")
        print(response.text)
    else:
        print("\n✅ Connection Established! Receiving data stream:\n")
        print("-" * 50)
        for line in response.iter_lines():
            if line:
                print(line.decode("utf-8"))
        print("\n" + "-" * 50)
        
except Exception as e:
    print(f"\n❌ Python Exception: {e}")
