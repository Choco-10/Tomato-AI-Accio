import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from app.config import get_settings
from app.errors import ProviderError
from app.providers import LLMProvider, retry_pause

MAX_PROVIDER_ATTEMPTS = 2


@dataclass
class Circuit:
    threshold: int = 3
    cooldown_seconds: float = 20
    failures: int = 0
    opened_until: float = 0
    latency_ms: float = 0
    samples: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def is_open(self) -> bool:
        async with self.lock:
            if self.opened_until and time.monotonic() >= self.opened_until:
                self.opened_until = 0
                self.failures = 0
            return self.opened_until > time.monotonic()

    async def record_failure(self) -> None:
        async with self.lock:
            self.failures += 1
            if self.failures >= self.threshold:
                self.opened_until = time.monotonic() + self.cooldown_seconds

    async def record_success(self, elapsed_ms: float) -> None:
        async with self.lock:
            self.failures = 0
            self.opened_until = 0
            self.samples += 1
            self.latency_ms += (elapsed_ms - self.latency_ms) / self.samples


class ProviderRouter:
    def __init__(self, providers: dict[str, LLMProvider]) -> None:
        self.providers = providers
        self.circuits = {name: Circuit() for name in providers}

    def order(self, policy: str, requested_model: str) -> list[str]:
        known = [
            name
            for name, provider in self.providers.items()
            if requested_model in {name, provider.model}
        ]
        remaining = [name for name in self.providers if name not in known]
        if policy == "fastest":
            remaining.sort(key=lambda name: self.circuits[name].latency_ms or float("inf"))
        elif policy == "best_quality":
            remaining.sort(key=lambda name: (name != "groq", name))
        else:
            rates = {
                "groq": (
                    get_settings().groq_input_inr_per_million
                    + get_settings().groq_output_inr_per_million
                ),
                "openrouter": (
                    get_settings().openrouter_input_inr_per_million
                    + get_settings().openrouter_output_inr_per_million
                ),
            }
            remaining.sort(key=lambda name: rates.get(name, float("inf")))
        return known + remaining

    async def complete(
        self,
        payload: dict[str, Any],
        policy: str,
        requested_model: str,
        fail_provider: str | None,
    ) -> tuple[dict[str, Any], str, bool, int]:
        errors: list[str] = []
        ordered = self.order(policy, requested_model)
        fallback_attempted = False
        for index, name in enumerate(ordered):
            fallback_attempted = fallback_attempted or index > 0
            circuit = self.circuits[name]
            if await circuit.is_open():
                errors.append(f"{name}: circuit open")
                continue
            provider = self.providers[name]
            for attempt in range(MAX_PROVIDER_ATTEMPTS):
                started = time.perf_counter()
                try:
                    if fail_provider == name:
                        raise ProviderError(
                            f"Provider '{name}' failed by chaos injection.", 503, True
                        )
                    response = await provider.complete(payload)
                    await circuit.record_success((time.perf_counter() - started) * 1000)
                    return response, name, index > 0, len(ordered)
                except ProviderError as exc:
                    errors.append(f"{name}: {exc}")
                    if exc.retryable and attempt < MAX_PROVIDER_ATTEMPTS - 1:
                        await retry_pause(attempt)
                        continue
                    await circuit.record_failure()
                    break
        raise ProviderError(
            "All configured providers failed. " + "; ".join(errors),
            503,
            False,
            fallback_attempted,
        )

    async def open_stream(
        self,
        payload: dict[str, Any],
        policy: str,
        requested_model: str,
        fail_provider: str | None,
    ) -> tuple[Any, Any, str, bool]:
        errors: list[str] = []
        ordered = self.order(policy, requested_model)
        fallback_attempted = False
        for index, name in enumerate(ordered):
            fallback_attempted = fallback_attempted or index > 0
            circuit = self.circuits[name]
            if await circuit.is_open():
                errors.append(f"{name}: circuit open")
                continue
            provider = self.providers[name]
            for attempt in range(MAX_PROVIDER_ATTEMPTS):
                if fail_provider == name:
                    exc = ProviderError(f"Provider '{name}' failed by chaos injection.", 503, True)
                    errors.append(f"{name}: {exc}")
                    if attempt < MAX_PROVIDER_ATTEMPTS - 1:
                        await retry_pause(attempt)
                        continue
                    await circuit.record_failure()
                    break
                manager = provider.stream(payload)
                started = time.perf_counter()
                entered = False
                try:
                    response = await manager.__aenter__()
                    entered = True
                    await circuit.record_success((time.perf_counter() - started) * 1000)
                    return manager, response, name, index > 0
                except ProviderError as exc:
                    if entered:
                        await manager.__aexit__(type(exc), exc, exc.__traceback__)
                    errors.append(f"{name}: {exc}")
                    if exc.retryable and attempt < MAX_PROVIDER_ATTEMPTS - 1:
                        await retry_pause(attempt)
                        continue
                    await circuit.record_failure()
                    break
        raise ProviderError(
            "All configured providers failed. " + "; ".join(errors),
            503,
            False,
            fallback_attempted,
        )
