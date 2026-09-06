from .base import BaseProvider, ProviderError


class OpenAICompatProvider(BaseProvider):
    """
    Provider برای APIهای OpenAI-compatible مثل Groq و NVIDIA.

    JSON mode به‌صورت پیش‌فرض قابل استفاده است، اما بعضی مدل‌های
    reasoning ممکن است با validator سرویس مشکل داشته باشند؛
    بنابراین بر اساس model تصمیم می‌گیریم.
    """

    def __init__(
        self,
        name: str,
        base_url: str,
        pool,
        supports_json_mode: bool = True,
        **kw,
    ):
        super().__init__(pool, **kw)
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.supports_json_mode = supports_json_mode

    def _model_supports_json_mode(self, model_id: str) -> bool:
        if not self.supports_json_mode:
            return False

        model = model_id.lower()

        # Qwen 3.6 روی Groq را بدون native JSON mode اجرا می‌کنیم.
        # مدل همچنان thinking/reasoning خودش را دارد.
        if "qwen/qwen3.6-27b" in model:
            return False

        return True

    async def _chat_once(
        self,
        key,
        model_id,
        system,
        user,
        temperature,
        max_tokens,
        json_mode,
    ) -> str:

        body = {
            "model": model_id,
            "messages": [
                {
                    "role": "system",
                    "content": system,
                },
                {
                    "role": "user",
                    "content": user,
                },
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }

        if json_mode and self._model_supports_json_mode(model_id):
            body["response_format"] = {
                "type": "json_object"
            }

        resp = await self.client.post(
            f"{self.base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            },
            json=body,
        )

        self._raise_for_status(resp, self.name)

        data = resp.json()

        try:
            msg = data["choices"][0]["message"]
        except (KeyError, IndexError):
            raise ProviderError(
                f"{self.name} malformed response: {str(data)[:300]}",
                None,
                key_related=False,
            )

        content = msg.get("content") or ""

        if isinstance(content, list):
            parts = []

            for item in content:
                if isinstance(item, dict):
                    text = item.get("text")
                    if text:
                        parts.append(str(text))

            content = "".join(parts)

        if not str(content).strip():
            raise ProviderError(
                f"{self.name} empty content",
                None,
                key_related=False,
            )

        return str(content)
