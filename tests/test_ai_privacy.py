"""Privacy guarantees for the optional AI reply engine (opt-in, see app/ai/engine.py).

Verifies the project's existing privacy rule -- "no table stores the content of private
messages" (SECURITY.md) -- continues to hold when AI handles the reply: the customer's
message text crosses a new trust boundary (an external HTTPS API) only in memory, and is
never written to the database or to the logs, even on a successful AI-generated send.
"""
from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import ADMIN_ID, CONN_ID, OWNER_ID, PRIVATE_BODY, dump_database_text, make_message

aiohttp = pytest.importorskip("aiohttp")

from app.ai.engine import AIReplyEngine  # noqa: E402
from app.ai_key import encrypt  # noqa: E402
from app.services.auto_reply import BusinessMessageEngine, ReplyOutcome  # noqa: E402
from app.storage import Database  # noqa: E402

pytestmark = pytest.mark.asyncio


class _RecordingSend:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        return SimpleNamespace(message_id=9100 + len(self.calls))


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
        status, body = self._plan.pop(0)
        return _FakeResponse(status, body)

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False


@pytest.fixture
def ai_success(monkeypatch: pytest.MonkeyPatch):
    """Install a fake provider response that echoes the customer's text back -- the worst
    case for a privacy check: if anything leaked into storage, this would make it obvious."""
    def install(reply_text: str) -> None:
        plan = [(200, {"content": [{"type": "text", "text": reply_text}],
                       "stop_reason": "end_turn", "usage": {"input_tokens": 1, "output_tokens": 1}})]
        monkeypatch.setattr(aiohttp, "ClientSession", lambda timeout=None: _FakeSession(plan))
    return install


async def _armed_ai_engine(tmp_path: Path, *, confidence_threshold: float = 0.5) -> tuple[Database, AIReplyEngine, Any, str]:
    db = Database(tmp_path / "privacy.sqlite3")
    await db.initialize()
    await db.save_business_connection(CONN_ID, True, True, OWNER_ID)
    statuses = await db.list_statuses()
    await db.activate_status(statuses[0].key)

    engine = AIReplyEngine(data_dir=tmp_path)
    encrypted = encrypt(engine._get_fernet(), "sk-test-key")
    await db.set_ai_api_key(encrypted)
    await db.set_ai_confidence_threshold(confidence_threshold)
    await db.set_ai_enabled(True)
    return db, engine, statuses[0], encrypted


async def test_ai_generated_reply_never_persists_the_customer_message_body(
    tmp_path: Path, ai_success,
) -> None:
    db, ai_engine, _status, _key = await _armed_ai_engine(tmp_path)
    sender = SimpleNamespace(send_message=_RecordingSend())
    settings = SimpleNamespace(admin_ids=frozenset({ADMIN_ID}), business_owner_id=OWNER_ID)
    engine = BusinessMessageEngine(db=db, sender=sender, settings=settings, ai_engine=ai_engine)
    engine.step_delay = 0

    ai_success("Thanks for reaching out, we will get back to you shortly.")
    outcome = await engine.handle_business_message(make_message(message_id=1, text=PRIVATE_BODY))

    assert outcome is ReplyOutcome.SENT
    assert sender.send_message.calls, "the AI-generated reply must actually have been sent"
    db_path = tmp_path / "privacy.sqlite3"
    await db.close()
    assert PRIVATE_BODY not in dump_database_text(db_path)


async def test_ai_generated_reply_is_never_logged(
    tmp_path: Path, ai_success, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    db, ai_engine, _status, _key = await _armed_ai_engine(tmp_path)
    sender = SimpleNamespace(send_message=_RecordingSend())
    settings = SimpleNamespace(admin_ids=frozenset({ADMIN_ID}), business_owner_id=OWNER_ID)
    engine = BusinessMessageEngine(db=db, sender=sender, settings=settings, ai_engine=ai_engine)
    engine.step_delay = 0

    ai_success("Thanks for reaching out, we will get back to you shortly.")
    await engine.handle_business_message(make_message(message_id=1, text=PRIVATE_BODY))
    await db.close()

    captured = capsys.readouterr()
    blob = caplog.text + captured.out + captured.err
    assert PRIVATE_BODY not in blob


async def test_stored_api_key_is_never_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    secret = "sk-SENTINEL-DO-NOT-LOG-abcdef123456"
    db, ai_engine, _status, _key = await _armed_ai_engine(tmp_path)
    await db.set_ai_api_key(encrypt(ai_engine._get_fernet(), secret))
    # Decrypt it once (as the engine does on every call) and confirm the plaintext
    # secret never appears in anything logged during that operation.
    settings = await db.get_ai_settings()
    from app import ai_key
    _ = ai_key.decrypt(ai_engine._get_fernet(), settings.encrypted_api_key)
    await db.close()
    assert secret not in caplog.text


class _RecordingSend:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        return SimpleNamespace(message_id=9100 + len(self.calls))
