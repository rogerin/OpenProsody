"""DeepSeek V4 Flash client for light regional text adaptation."""

from typing import Any

import httpx

from myvoice.regional import build_adaptation_messages


class RegionalAdaptationError(RuntimeError):
    """Raised when regional adaptation cannot produce a usable response."""


class DeepSeekAdapter:
    """Small OpenAI-compatible client scoped to regional text adaptation."""

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str = "https://api.deepseek.com",
        model: str = "deepseek-v4-flash",
        client: httpx.Client | None = None,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=httpx.Timeout(45, connect=10))

    def close(self) -> None:
        """Release the HTTP connection pool when this adapter owns it."""
        if self._owns_client:
            self._client.close()

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def adapt(self, *, state_code: str, text: str) -> str:
        if not self.available:
            raise RegionalAdaptationError("DEEPSEEK_API_KEY não configurada")

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": build_adaptation_messages(state_code, text),
            "thinking": {"type": "disabled"},
            "temperature": 0.2,
            "max_tokens": min(2048, max(128, len(text) * 2)),
            "stream": False,
        }
        try:
            response = self._client.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
            response.raise_for_status()
            body = response.json()
            content = body["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise TypeError("Provider content is not text")
            adapted_text = content.strip()
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            raise RegionalAdaptationError("Não foi possível adaptar o texto agora") from exc

        if not adapted_text:
            raise RegionalAdaptationError("O DeepSeek devolveu um texto vazio")
        return adapted_text
