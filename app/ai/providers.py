"""Unified LLMProvider interface. All AI calls go through here — never scattered in business code."""

from __future__ import annotations

import hashlib
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import structlog
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

logger = structlog.get_logger(__name__)


@dataclass
class GenerationRequest:
    """Input contract for all LLM providers."""

    prompt: str
    request_id: str
    system_prompt: str = ""
    max_tokens: int = 2000
    temperature: float = 0.7
    # Extra provider-specific params passed through transparently
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def prompt_hash(self) -> str:
        """SHA-256 of prompt + system_prompt for cache key and dedup."""
        content = f"{self.system_prompt}\n{self.prompt}"
        return hashlib.sha256(content.encode()).hexdigest()


@dataclass
class GenerationResponse:
    """Output contract from all LLM providers."""

    text: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    cost_rub: float
    cache_hit: bool = False
    fallback_used: bool = False


class LLMProvider(ABC):
    """Base class for all AI provider adapters."""

    name: str = ""

    @abstractmethod
    async def generate(self, request: GenerationRequest) -> GenerationResponse:
        """Call the provider and return a structured response.

        Args:
            request: Prompt, tokens, temperature and idempotency key.

        Returns:
            GenerationResponse with text, token counts, latency, and cost.

        Raises:
            ProviderError: On authentication failure, quota exhaustion, or timeout.
        """

    async def health_check(self) -> bool:
        """Return True if the provider is reachable and responding within SLA."""
        try:
            resp = await self.generate(
                GenerationRequest(
                    prompt="ping",
                    request_id="healthcheck",
                    max_tokens=5,
                    temperature=0.0,
                )
            )
            return bool(resp.text)
        except Exception:
            return False


class ProviderError(Exception):
    """Raised when an AI provider call fails after all retries."""

    def __init__(self, provider: str, message: str, retriable: bool = True) -> None:
        super().__init__(message)
        self.provider = provider
        self.retriable = retriable


class YandexGPTProvider(LLMProvider):
    """YandexGPT Lite/Pro via LiteLLM proxy."""

    name = "yandexgpt"

    def __init__(self, api_key: str, folder_id: str, model: str = "yandexgpt-lite") -> None:
        self._api_key = api_key
        self._folder_id = folder_id
        self._model = model

    @retry(
        retry=retry_if_exception_type(ProviderError),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=16),
        reraise=True,
    )
    async def generate(self, request: GenerationRequest) -> GenerationResponse:
        """Call YandexGPT via LiteLLM.

        Args:
            request: Prompt payload with idempotency key.

        Returns:
            GenerationResponse with Yandex token costs.

        Raises:
            ProviderError: On API error, timeout, or quota exhaustion.
        """
        import litellm  # noqa: PLC0415

        start = time.monotonic()
        try:
            messages: list[dict[str, str]] = []
            if request.system_prompt:
                messages.append({"role": "system", "content": request.system_prompt})
            messages.append({"role": "user", "content": request.prompt})

            response = await litellm.acompletion(
                model=f"yandexgpt/{self._model}",
                messages=messages,
                max_tokens=request.max_tokens,
                temperature=request.temperature,
                api_key=self._api_key,
                extra_headers={"x-folder-id": self._folder_id},
                timeout=30,
            )
            latency_ms = int((time.monotonic() - start) * 1000)

            usage = response.usage
            # YandexGPT pricing: ~0.02 ₽/1k tokens (lite) — approximate; update via config
            cost_rub = (usage.total_tokens / 1000) * 0.02

            log = logger.bind(
                provider=self.name,
                model=self._model,
                latency_ms=latency_ms,
                tokens=usage.total_tokens,
            )
            log.info("yandexgpt_generation_ok")

            return GenerationResponse(
                text=response.choices[0].message.content or "",
                provider=self.name,
                model=self._model,
                input_tokens=usage.prompt_tokens,
                output_tokens=usage.completion_tokens,
                latency_ms=latency_ms,
                cost_rub=cost_rub,
            )
        except Exception as exc:
            latency_ms = int((time.monotonic() - start) * 1000)
            logger.warning(
                "yandexgpt_generation_failed",
                provider=self.name,
                error=str(exc),
                latency_ms=latency_ms,
            )
            raise ProviderError(self.name, str(exc)) from exc


class GeminiFlashProvider(LLMProvider):
    """Gemini Flash — fallback provider when YandexGPT is unavailable."""

    name = "gemini"

    def __init__(self, api_key: str, model: str = "gemini/gemini-1.5-flash") -> None:
        self._api_key = api_key
        self._model = model

    @retry(
        retry=retry_if_exception_type(ProviderError),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=16),
        reraise=True,
    )
    async def generate(self, request: GenerationRequest) -> GenerationResponse:
        """Call Gemini Flash via LiteLLM as fallback.

        Args:
            request: Prompt payload.

        Returns:
            GenerationResponse marked with fallback_used=True.

        Raises:
            ProviderError: On API error or timeout.
        """
        import litellm  # noqa: PLC0415

        start = time.monotonic()
        try:
            messages: list[dict[str, str]] = []
            if request.system_prompt:
                messages.append({"role": "system", "content": request.system_prompt})
            messages.append({"role": "user", "content": request.prompt})

            response = await litellm.acompletion(
                model=self._model,
                messages=messages,
                max_tokens=request.max_tokens,
                temperature=request.temperature,
                api_key=self._api_key,
                timeout=30,
            )
            latency_ms = int((time.monotonic() - start) * 1000)
            usage = response.usage
            # Gemini Flash pricing: ~0.0001 USD/1k tokens ≈ 0.009 ₽
            cost_rub = (usage.total_tokens / 1000) * 0.009

            logger.info(
                "gemini_generation_ok",
                provider=self.name,
                latency_ms=latency_ms,
                tokens=usage.total_tokens,
            )

            return GenerationResponse(
                text=response.choices[0].message.content or "",
                provider=self.name,
                model=self._model,
                input_tokens=usage.prompt_tokens,
                output_tokens=usage.completion_tokens,
                latency_ms=latency_ms,
                cost_rub=cost_rub,
                fallback_used=True,
            )
        except Exception as exc:
            latency_ms = int((time.monotonic() - start) * 1000)
            logger.warning(
                "gemini_generation_failed",
                error=str(exc),
                latency_ms=latency_ms,
            )
            raise ProviderError(self.name, str(exc)) from exc
