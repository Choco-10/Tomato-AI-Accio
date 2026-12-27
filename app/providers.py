import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx

from app.config import Settings, get_settings
from app.errors import ProviderError


class LLMProvider:
    name: str
    model: str

    def __init__(self, name: str, base_url: str, api_key: str, model: str) -> None:
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model

    def prepare(self, payload: dict[str, Any]) -> dict[str, Any]:
        request = dict(payload)
        request["model"] = self.model
        return request

    def headers(self) -> dict[str, str]:
        if not self.api_key:
            raise ProviderError(f"Provider '{self.name}' is not configured.", 503)
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        if self.name == "openrouter":
            headers["HTTP-Referer"] = "https://tomato-ai-accio.vercel.app"
            headers["X-Title"] = "Tomato AI Platform"
        return headers

    async def complete(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            timeout = get_settings().provider_timeout_seconds
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=8.0)) as client:
                response = await client.post(
                    f"{self.base_url}/chat/completions",
                    headers=self.headers(),
                    json=self.prepare(payload),
                )
        except httpx.TimeoutException as exc:
            raise ProviderError(f"Provider '{self.name}' timed out.", 504, True) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"Provider '{self.name}' request failed.", 502, True) from exc
        return self._decode_response(response)

    @asynccontextmanager
    async def stream(self, payload: dict[str, Any]) -> AsyncIterator[httpx.Response]:
        client = httpx.AsyncClient(timeout=httpx.Timeout(90.0, connect=8.0))
        try:
            request = client.build_request(
                "POST",
                f"{self.base_url}/chat/completions",
                headers=self.headers(),
                json=self.prepare(payload),
            )
            response = await client.send(request, stream=True)
            if response.is_error:
                body = await response.aread()
                message = self._error_message(body)
                retryable = response.status_code == 429 or response.status_code >= 500
                raise ProviderError(
                    f"Provider '{self.name}' returned HTTP {response.status_code}: {message}",
                    response.status_code,
                    retryable,
                )
            yield response
        except httpx.TimeoutException as exc:
            raise ProviderError(f"Provider '{self.name}' timed out.", 504, True) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"Provider '{self.name}' stream failed.", 502, True) from exc
        finally:
            await client.aclose()

    @staticmethod
    def _error_message(body: bytes) -> str:
        try:
            data = json.loads(body)
            if isinstance(data, dict):
                error = data.get("error", data)
                if isinstance(error, dict):
                    error = error.get("message", error)
                return str(error)[:500]
            return str(data)[:500]
        except (json.JSONDecodeError, UnicodeDecodeError):
            return body.decode("utf-8", errors="replace")[:500]

    @classmethod
    def _decode_response(cls, response: httpx.Response) -> dict[str, Any]:
        if response.is_error:
            message = cls._error_message(response.content)
            retryable = response.status_code == 429 or response.status_code >= 500
            raise ProviderError(
                f"Provider returned HTTP {response.status_code}: {message}",
                response.status_code,
                retryable,
            )
        try:
            return response.json()
        except ValueError as exc:
            raise ProviderError("Provider returned an invalid JSON response.") from exc


def configured_providers(settings: Settings | None = None) -> dict[str, LLMProvider]:
    settings = settings or get_settings()
    return {
        "groq": LLMProvider(
            "groq",
            "https://api.groq.com/openai/v1",
            settings.groq_api_key,
            settings.groq_model,
        ),
        "openrouter": LLMProvider(
            "openrouter",
            "https://openrouter.ai/api/v1",
            settings.openrouter_api_key,
            settings.openrouter_model,
        ),
    }


async def retry_pause(attempt: int) -> None:
    await asyncio.sleep(min(0.2 * (2**attempt), 1.0))
