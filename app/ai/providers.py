"""Provider-independent AI client interface, with HTTP clients for Claude, OpenAI and
Gemini chat/completion APIs.

Design rules (see docs/AI_INTEGRATION_GUIDE.md for the full rationale):
  * Every provider is called with an explicit timeout and at most ONE retry, only for a
    transient failure (timeout, connection error, HTTP 5xx). An HTTP 4xx (bad key, bad
    request, rate limited) is never retried here -- app.ai.engine decides what to do.
  * The customer's message text is sent to the provider over HTTPS and is NEVER logged,
    NEVER included in an exception message, and NEVER written to the database by this
    module. Only the exception TYPE and HTTP status code are surfaced in errors.
  * None of these APIs return a calibrated confidence score. ``AIReply.confidence`` is a
    HEURISTIC proxy derived from the response shape (did the model finish cleanly? is the
    text non-empty and not an explicit refusal?) -- see ``_heuristic_confidence``. It is
    documented as a heuristic everywhere it is used; it is not a claim that the provider
    scored its own answer.
  * Endpoint URLs, request/response shapes and model names are those documented by each
    provider at the time this was written. Verify against the current official API
    documentation before relying on this in production (providers change these without
    the courtesy of a major version bump); see the per-provider docstring for the specific
    endpoint assumed.
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass

import aiohttp

logger = logging.getLogger("ziko.ai")

_REFUSAL_MARKERS = (
    "i cannot", "i can't", "i won't", "as an ai", "i'm not able to",
    "\u0646\u0645\u06cc\u200c\u062a\u0648\u0627\u0646\u0645", "\u0645\u062c\u0627\u0632 \u0646\u06cc\u0633\u062a\u0645",
)


class AIProviderError(RuntimeError):
    """A provider call failed. The message never contains the API key or message text."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True, slots=True)
class AIReply:
    """One generated reply. ``confidence`` is a heuristic (see module docstring), not a
    provider-reported probability -- none of the three APIs expose one."""

    text: str
    confidence: float  # heuristic, 0.0-1.0
    tokens_used: int
    provider: str
    model: str


def _heuristic_confidence(*, text: str, finished_cleanly: bool) -> float:
    """Heuristic only (see module docstring): no provider used here returns a real
    confidence score. 0.0 = refusal/empty (never use), 0.5 = truncated (usable but the
    model ran out of room), 1.0 = finished normally with non-empty text."""
    stripped = text.strip()
    if not stripped:
        return 0.0
    lowered = stripped.lower()
    if any(marker in lowered for marker in _REFUSAL_MARKERS):
        return 0.0
    return 1.0 if finished_cleanly else 0.5


class AIProvider(ABC):
    """One chat-completion provider. Stateless: a fresh aiohttp session per call (these
    calls are infrequent -- one per auto-reply at most -- so connection reuse is not
    worth the complexity of a long-lived session shared across tenants/bots)."""

    name: str

    @abstractmethod
    async def complete(
        self, *, api_key: str, model: str, system_prompt: str, user_text: str,
        max_tokens: int, timeout_seconds: float,
    ) -> AIReply:
        """Raise AIProviderError (set ``retryable`` for timeouts/5xx) on any failure."""


async def _post_json(
    url: str, *, headers: dict[str, str], payload: dict, timeout_seconds: float,
) -> dict:
    """Shared one-retry-on-transient-failure POST. Never logs the request or response
    body (both may contain the customer's message text or, in the request, the API key)."""
    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    last_exc: BaseException | None = None
    for attempt in (1, 2):
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(url, headers=headers, json=payload) as resp:
                    if resp.status >= 500:
                        last_exc = AIProviderError(f"provider returned HTTP {resp.status}", retryable=True)
                        if attempt == 1:
                            continue
                        raise last_exc
                    if resp.status >= 400:
                        # Never retried: a bad key or bad request will not succeed on retry,
                        # and retrying a 429 immediately would make rate limiting worse.
                        raise AIProviderError(f"provider rejected the request (HTTP {resp.status})")
                    return await resp.json()
        except TimeoutError as exc:
            last_exc = AIProviderError("provider request timed out", retryable=True)
            if attempt == 1:
                continue
            raise last_exc from exc
        except aiohttp.ClientError as exc:
            last_exc = AIProviderError(f"provider connection error ({type(exc).__name__})", retryable=True)
            if attempt == 1:
                continue
            raise last_exc from exc
    assert last_exc is not None  # pragma: no cover - loop always returns or raises
    raise last_exc


class AnthropicProvider(AIProvider):
    """Anthropic Messages API: POST https://api.anthropic.com/v1/messages
    (``anthropic-version`` header, ``x-api-key`` auth). Verify model names and the
    current API version against https://docs.anthropic.com before production use."""

    name = "anthropic"
    API_URL = "https://api.anthropic.com/v1/messages"
    API_VERSION = "2023-06-01"

    async def complete(
        self, *, api_key: str, model: str, system_prompt: str, user_text: str,
        max_tokens: int, timeout_seconds: float,
    ) -> AIReply:
        payload = {
            "model": model or "claude-3-5-haiku-latest",
            "max_tokens": max_tokens,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_text}],
        }
        headers = {
            "x-api-key": api_key,
            "anthropic-version": self.API_VERSION,
            "content-type": "application/json",
        }
        data = await _post_json(self.API_URL, headers=headers, payload=payload,
                                timeout_seconds=timeout_seconds)
        try:
            blocks = data["content"]
            text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
            stop_reason = data.get("stop_reason")
            usage = data.get("usage") or {}
            tokens = int(usage.get("input_tokens", 0)) + int(usage.get("output_tokens", 0))
        except (KeyError, TypeError, ValueError) as exc:
            raise AIProviderError(f"unexpected response shape ({type(exc).__name__})") from None
        confidence = _heuristic_confidence(text=text, finished_cleanly=stop_reason == "end_turn")
        return AIReply(text=text.strip(), confidence=confidence, tokens_used=tokens,
                       provider=self.name, model=payload["model"])


class OpenAIProvider(AIProvider):
    """OpenAI Chat Completions API: POST https://api.openai.com/v1/chat/completions
    (bearer auth). Verify model names against https://platform.openai.com/docs before
    production use."""

    name = "openai"
    API_URL = "https://api.openai.com/v1/chat/completions"

    async def complete(
        self, *, api_key: str, model: str, system_prompt: str, user_text: str,
        max_tokens: int, timeout_seconds: float,
    ) -> AIReply:
        payload = {
            "model": model or "gpt-4o-mini",
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_text},
            ],
        }
        headers = {"Authorization": f"Bearer {api_key}", "content-type": "application/json"}
        data = await _post_json(self.API_URL, headers=headers, payload=payload,
                                timeout_seconds=timeout_seconds)
        try:
            choice = data["choices"][0]
            text = choice["message"]["content"] or ""
            finish_reason = choice.get("finish_reason")
            usage = data.get("usage") or {}
            tokens = int(usage.get("total_tokens", 0))
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise AIProviderError(f"unexpected response shape ({type(exc).__name__})") from None
        confidence = _heuristic_confidence(text=text, finished_cleanly=finish_reason == "stop")
        return AIReply(text=text.strip(), confidence=confidence, tokens_used=tokens,
                       provider=self.name, model=payload["model"])


class GeminiProvider(AIProvider):
    """Google Gemini generateContent API:
    POST https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key=...
    Verify model names against https://ai.google.dev/gemini-api/docs before production use."""

    name = "gemini"
    API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

    async def complete(
        self, *, api_key: str, model: str, system_prompt: str, user_text: str,
        max_tokens: int, timeout_seconds: float,
    ) -> AIReply:
        model_name = model or "gemini-1.5-flash"
        url = f"{self.API_BASE}/{model_name}:generateContent?key={api_key}"
        payload = {
            "contents": [{"role": "user", "parts": [{"text": user_text}]}],
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "generationConfig": {"maxOutputTokens": max_tokens},
        }
        # The API key travels in the URL for this endpoint (Google's documented scheme);
        # never log the URL for this provider.
        data = await _post_json(url, headers={"content-type": "application/json"},
                                payload=payload, timeout_seconds=timeout_seconds)
        try:
            candidate = data["candidates"][0]
            parts = candidate["content"]["parts"]
            text = "".join(p.get("text", "") for p in parts)
            finish_reason = candidate.get("finishReason")
            usage = data.get("usageMetadata") or {}
            tokens = int(usage.get("totalTokenCount", 0))
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise AIProviderError(f"unexpected response shape ({type(exc).__name__})") from None
        confidence = _heuristic_confidence(text=text, finished_cleanly=finish_reason == "STOP")
        return AIReply(text=text.strip(), confidence=confidence, tokens_used=tokens,
                       provider=self.name, model=model_name)


_PROVIDERS: dict[str, AIProvider] = {
    "anthropic": AnthropicProvider(),
    "openai": OpenAIProvider(),
    "gemini": GeminiProvider(),
}


def get_provider(name: str) -> AIProvider:
    try:
        return _PROVIDERS[name]
    except KeyError:
        raise AIProviderError(f"unknown AI provider: {name!r}") from None
