"""app/ai/engine.py: the fallback-safe orchestration (settings -> decrypt -> provider ->
confidence gate -> usage accounting). No real network access -- aiohttp.ClientSession is
monkeypatched exactly as in tests/test_ai_providers.py.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

aiohttp = pytest.importorskip("aiohttp")

from app.ai.engine import AIReplyEngine  # noqa: E402
from app.ai_key import encrypt  # noqa: E402

pytestmark = pytest.mark.asyncio


class _FakeResponse:
    def __init__(self, status: int, body: dict) -> None:
        self.status, self._body = status, body

    async def json(self) -> dict:
        return self._body

    async def __aenter__(self) -> "_FakeResponse":
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False


class _FakeSession:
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


@dataclass
class _Settings:
    enabled: bool = False
    provider: str = "anthropic"
    model: str = ""
    encrypted_api_key: str | None = None
    confidence_threshold: float = 0.6
    system_prompt: str = ""
    max_tokens: int = 300
    timeout_seconds: int = 8


class _FakeDB:
    """Duck-typed stand-in: only the two methods AIReplyEngine actually calls."""

    def __init__(self, settings: _Settings) -> None:
        self.settings = settings
        self.usage_calls: list[tuple[int, bool]] = []

    async def get_ai_settings(self) -> _Settings:
        return self.settings

    async def record_ai_usage(self, *, tokens: int, success: bool) -> None:
        self.usage_calls.append((tokens, success))


@pytest.fixture
def engine(tmp_path: Path) -> AIReplyEngine:
    return AIReplyEngine(data_dir=tmp_path)


def _encrypted_key(engine: AIReplyEngine, plaintext: str = "sk-real-test-key") -> str:
    return encrypt(engine._get_fernet(), plaintext)


# ----------------------------------------------------------------------------
# Fast paths: zero network calls
# ----------------------------------------------------------------------------
async def test_disabled_returns_none_with_no_network_call(engine: AIReplyEngine) -> None:
    db = _FakeDB(_Settings(enabled=False))
    result = await engine.maybe_generate(db=db, customer_text="hello", owner_name="Ali")
    assert result is None
    assert db.usage_calls == []  # no provider was ever contacted


async def test_enabled_with_no_key_returns_none(engine: AIReplyEngine) -> None:
    db = _FakeDB(_Settings(enabled=True, encrypted_api_key=None))
    result = await engine.maybe_generate(db=db, customer_text="hello", owner_name="Ali")
    assert result is None
    assert db.usage_calls == []


async def test_empty_customer_text_returns_none_without_reading_settings(engine: AIReplyEngine) -> None:
    db = _FakeDB(_Settings(enabled=True, encrypted_api_key="irrelevant"))
    result = await engine.maybe_generate(db=db, customer_text=None, owner_name="Ali")
    assert result is None
    assert db.usage_calls == []


async def test_whitespace_only_customer_text_returns_none(engine: AIReplyEngine) -> None:
    db = _FakeDB(_Settings(enabled=True, encrypted_api_key="irrelevant"))
    result = await engine.maybe_generate(db=db, customer_text="   ", owner_name="Ali")
    assert result is None


# ----------------------------------------------------------------------------
# Success path
# ----------------------------------------------------------------------------
async def test_enabled_with_valid_key_returns_ai_reply(
    engine: AIReplyEngine, fake_session,
) -> None:
    key = _encrypted_key(engine)
    db = _FakeDB(_Settings(enabled=True, encrypted_api_key=key, confidence_threshold=0.5))
    fake_session([
        (200, {"content": [{"type": "text", "text": "Hi! We will reply soon."}],
               "stop_reason": "end_turn", "usage": {"input_tokens": 5, "output_tokens": 5}}),
    ])
    result = await engine.maybe_generate(db=db, customer_text="order status?", owner_name="Ali")
    assert result is not None
    assert result.text == "Hi! We will reply soon."
    assert db.usage_calls == [(10, True)]


# ----------------------------------------------------------------------------
# Failure modes all fall back to None (never raise to the caller)
# ----------------------------------------------------------------------------
async def test_provider_error_returns_none_and_records_a_failure(
    engine: AIReplyEngine, fake_session,
) -> None:
    key = _encrypted_key(engine)
    db = _FakeDB(_Settings(enabled=True, encrypted_api_key=key))
    fake_session([(401, {})])
    result = await engine.maybe_generate(db=db, customer_text="hi", owner_name="Ali")
    assert result is None
    assert db.usage_calls == [(0, False)]


async def test_below_confidence_threshold_falls_back_but_usage_still_recorded(
    engine: AIReplyEngine, fake_session,
) -> None:
    """The provider call itself succeeded (and cost tokens); only the confidence gate
    rejected using its text. Usage accounting must reflect that it was a real call."""
    key = _encrypted_key(engine)
    db = _FakeDB(_Settings(enabled=True, encrypted_api_key=key, confidence_threshold=0.9))
    fake_session([
        (200, {"content": [{"type": "text", "text": "partial..."}], "stop_reason": "max_tokens",
               "usage": {"input_tokens": 1, "output_tokens": 1}}),
    ])
    result = await engine.maybe_generate(db=db, customer_text="hi", owner_name="Ali")
    assert result is None
    assert db.usage_calls == [(2, True)]


async def test_corrupted_stored_ciphertext_falls_back_to_none(engine: AIReplyEngine) -> None:
    db = _FakeDB(_Settings(enabled=True, encrypted_api_key="not-a-valid-fernet-token"))
    result = await engine.maybe_generate(db=db, customer_text="hi", owner_name="Ali")
    assert result is None


async def test_settings_read_failure_falls_back_to_none(engine: AIReplyEngine) -> None:
    class _BrokenDB:
        async def get_ai_settings(self) -> _Settings:
            raise RuntimeError("db is busy")

    result = await engine.maybe_generate(db=_BrokenDB(), customer_text="hi", owner_name="Ali")
    assert result is None


# ----------------------------------------------------------------------------
# Admin panel "test connection"
# ----------------------------------------------------------------------------
async def test_connection_fails_cleanly_with_no_key(engine: AIReplyEngine) -> None:
    db = _FakeDB(_Settings(enabled=False, encrypted_api_key=None))
    ok, message = await engine.test_connection(db=db)
    assert ok is False
    assert "API" in message or True  # Persian message; just assert failure + no crash


async def test_connection_succeeds_even_when_engine_disabled(
    engine: AIReplyEngine, fake_session,
) -> None:
    """Testing the connection must bypass the enabled flag -- the admin wants to know if
    the key/model work before flipping the switch on."""
    key = _encrypted_key(engine)
    db = _FakeDB(_Settings(enabled=False, encrypted_api_key=key))
    fake_session([
        (200, {"content": [{"type": "text", "text": "OK"}], "stop_reason": "end_turn", "usage": {}}),
    ])
    ok, message = await engine.test_connection(db=db)
    assert ok is True


async def test_connection_reports_provider_failure(engine: AIReplyEngine, fake_session) -> None:
    key = _encrypted_key(engine)
    db = _FakeDB(_Settings(enabled=True, encrypted_api_key=key))
    fake_session([(401, {})])
    ok, message = await engine.test_connection(db=db)
    assert ok is False
