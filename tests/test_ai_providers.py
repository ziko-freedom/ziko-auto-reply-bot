"""app/ai/providers.py: provider dispatch, retry policy, error classification and the
confidence heuristic. No real network access -- aiohttp.ClientSession is monkeypatched.
"""
from __future__ import annotations

from typing import Any

import pytest

aiohttp = pytest.importorskip("aiohttp")

from app.ai.providers import (  # noqa: E402
    AIProviderError,
    AnthropicProvider,
    GeminiProvider,
    OpenAIProvider,
    _heuristic_confidence,
    get_provider,
)

# Applied per-test below (not module-wide): three tests here are sync, and a blanket
# pytestmark would make pytest-asyncio warn on them (harmless, but noisy).


class _FakeResponse:
    def __init__(self, status: int, body: dict) -> None:
        self.status = status
        self._body = body

    async def json(self) -> dict:
        return self._body

    async def __aenter__(self) -> "_FakeResponse":
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False


class _FakeSession:
    """``plan`` is consumed one item per ``post()`` call: an (status, body) tuple or an
    exception instance to raise."""

    def __init__(self, plan: list) -> None:
        self._plan = plan

    def post(self, url: str, *, headers: dict | None = None, json: dict | None = None) -> Any:
        item = self._plan.pop(0)
        if isinstance(item, BaseException):
            raise item
        status, body = item
        return _FakeResponse(status, body)

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False


@pytest.fixture
def fake_session(monkeypatch: pytest.MonkeyPatch):
    def install(plan: list) -> None:
        monkeypatch.setattr(aiohttp, "ClientSession", lambda timeout=None: _FakeSession(plan))
    return install


# ----------------------------------------------------------------------------
# Confidence heuristic (pure function; documented as a heuristic, not a provider score)
# ----------------------------------------------------------------------------
@pytest.mark.parametrize(
    "text,finished_cleanly,expected",
    [
        ("Sure, here is the info you need.", True, 1.0),
        ("Sure, here is the info you ne", False, 0.5),
        ("", True, 0.0),
        ("   ", True, 0.0),
        ("I cannot help with that request.", True, 0.0),
        ("نمی‌توانم به این درخواست پاسخ بدهم.", True, 0.0),
        ("مجاز نیستم این کار را انجام دهم.", True, 0.0),
    ],
)
def test_heuristic_confidence(text: str, finished_cleanly: bool, expected: float) -> None:
    assert _heuristic_confidence(text=text, finished_cleanly=finished_cleanly) == expected


# ----------------------------------------------------------------------------
# Provider registry
# ----------------------------------------------------------------------------
def test_get_provider_resolves_all_three() -> None:
    assert isinstance(get_provider("anthropic"), AnthropicProvider)
    assert isinstance(get_provider("openai"), OpenAIProvider)
    assert isinstance(get_provider("gemini"), GeminiProvider)


def test_get_provider_rejects_unknown_name() -> None:
    with pytest.raises(AIProviderError):
        get_provider("unknown-provider")


# ----------------------------------------------------------------------------
# Anthropic
# ----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_anthropic_success(fake_session) -> None:
    fake_session([
        (200, {"content": [{"type": "text", "text": "Hello there!"}], "stop_reason": "end_turn",
               "usage": {"input_tokens": 10, "output_tokens": 5}}),
    ])
    reply = await AnthropicProvider().complete(
        api_key="sk-ant-fake", model="", system_prompt="be nice", user_text="hi",
        max_tokens=50, timeout_seconds=5,
    )
    assert reply.text == "Hello there!"
    assert reply.confidence == 1.0
    assert reply.tokens_used == 15
    assert reply.provider == "anthropic"


@pytest.mark.asyncio
async def test_anthropic_retries_once_on_5xx_then_succeeds(fake_session) -> None:
    fake_session([
        (500, {}),
        (200, {"content": [{"type": "text", "text": "Recovered!"}], "stop_reason": "end_turn",
               "usage": {}}),
    ])
    reply = await AnthropicProvider().complete(
        api_key="k", model="", system_prompt="s", user_text="u", max_tokens=50, timeout_seconds=5,
    )
    assert reply.text == "Recovered!"


@pytest.mark.asyncio
async def test_anthropic_4xx_is_never_retried(fake_session) -> None:
    fake_session([(401, {})])  # only one item: a retry would raise IndexError on an empty pop
    with pytest.raises(AIProviderError):
        await AnthropicProvider().complete(
            api_key="bad", model="", system_prompt="s", user_text="u",
            max_tokens=50, timeout_seconds=5,
        )


@pytest.mark.asyncio
async def test_anthropic_persistent_5xx_raises_retryable_after_one_retry(fake_session) -> None:
    fake_session([(500, {}), (500, {})])  # exactly 2 attempts, then give up
    with pytest.raises(AIProviderError) as exc_info:
        await AnthropicProvider().complete(
            api_key="k", model="", system_prompt="s", user_text="u",
            max_tokens=50, timeout_seconds=5,
        )
    assert exc_info.value.retryable is True


@pytest.mark.asyncio
async def test_anthropic_malformed_response_raises_sanitized_error(fake_session) -> None:
    fake_session([(200, {"unexpected": "shape"})])
    with pytest.raises(AIProviderError):
        await AnthropicProvider().complete(
            api_key="k", model="", system_prompt="s", user_text="u",
            max_tokens=50, timeout_seconds=5,
        )


@pytest.mark.asyncio
async def test_timeout_is_retried_once_then_raises_retryable(fake_session) -> None:
    fake_session([TimeoutError(), TimeoutError()])
    with pytest.raises(AIProviderError) as exc_info:
        await AnthropicProvider().complete(
            api_key="k", model="", system_prompt="s", user_text="u",
            max_tokens=50, timeout_seconds=1,
        )
    assert exc_info.value.retryable is True


@pytest.mark.asyncio
async def test_connection_error_is_retried_once_then_raises_retryable(fake_session) -> None:
    fake_session([aiohttp.ClientConnectionError("boom"), aiohttp.ClientConnectionError("boom")])
    with pytest.raises(AIProviderError) as exc_info:
        await AnthropicProvider().complete(
            api_key="k", model="", system_prompt="s", user_text="u",
            max_tokens=50, timeout_seconds=1,
        )
    assert exc_info.value.retryable is True


# ----------------------------------------------------------------------------
# OpenAI / Gemini
# ----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_openai_success(fake_session) -> None:
    fake_session([
        (200, {"choices": [{"message": {"content": "OpenAI reply"}, "finish_reason": "stop"}],
               "usage": {"total_tokens": 42}}),
    ])
    reply = await OpenAIProvider().complete(
        api_key="sk-oa", model="", system_prompt="s", user_text="u", max_tokens=50, timeout_seconds=5,
    )
    assert reply.text == "OpenAI reply"
    assert reply.tokens_used == 42
    assert reply.provider == "openai"


@pytest.mark.asyncio
async def test_gemini_success(fake_session) -> None:
    fake_session([
        (200, {"candidates": [{"content": {"parts": [{"text": "Gemini reply"}]},
                                "finishReason": "STOP"}],
               "usageMetadata": {"totalTokenCount": 20}}),
    ])
    reply = await GeminiProvider().complete(
        api_key="k-gem", model="", system_prompt="s", user_text="u", max_tokens=50, timeout_seconds=5,
    )
    assert reply.text == "Gemini reply"
    assert reply.tokens_used == 20
    assert reply.provider == "gemini"
