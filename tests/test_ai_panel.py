"""Owner panel "🤖 هوش مصنوعی" through the real admin router (recording session, no
network). Follows the same custom-construction pattern as
tests/test_logging_setup.py::_child_logs_command (the shared ``admin`` fixture does not
pass ``ai_engine=``, so the AI panel is only reachable when built explicitly here).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("aiogram")
aiohttp = pytest.importorskip("aiohttp")

from conftest import ADMIN_ID, AdminHarness, STRANGER_ID, _build_recording_session  # noqa: E402

from app.ai.engine import AIReplyEngine  # noqa: E402
from app.ai_key import decrypt  # noqa: E402
from app.config import load_settings  # noqa: E402
from app.handlers.admin import create_admin_router  # noqa: E402
from app.keyboards.admin import AdminCB  # noqa: E402
from app.storage import Database  # noqa: E402

BOT_TOKEN = "123456789:AAFakeTokenForTestsOnly_DoNotUse_0123456"


def data(action: str, key: str = "") -> str:
    return AdminCB(action=action, key=key).pack()


def texts(calls: list[tuple[str, dict[str, Any]]]) -> list[str]:
    """Text of every SendMessage/EditMessageText AND AnswerCallbackQuery (toast/alert)
    call -- a refusal is shown to the admin as a callback alert (see
    app/handlers/ai_panel.py's ``deps.answer(..., show_alert=True)`` calls), not as a
    new/edited message; a helper that only looked at the latter would never see it."""
    return [str(p.get("text", "")) for name, p in calls
            if name in ("SendMessage", "EditMessageText", "AnswerCallbackQuery")]


@pytest.fixture
async def ai_admin(tmp_path: Path) -> AdminHarness:
    from aiogram import Bot, Dispatcher
    from aiogram.fsm.storage.memory import MemoryStorage

    settings = load_settings({
        "BOT_TOKEN": BOT_TOKEN, "ADMIN_IDS": str(ADMIN_ID),
        "DATABASE_PATH": str(tmp_path / "ai-admin.sqlite3"),
    })
    db = Database(tmp_path / "ai-admin.sqlite3")
    await db.initialize()
    engine = AIReplyEngine(data_dir=tmp_path)
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(create_admin_router(db, settings, ai_engine=engine))
    session = _build_recording_session()
    bot = Bot(token=BOT_TOKEN, session=session)
    harness = AdminHarness(dispatcher=dp, bot=bot, session=session, db=db)
    harness.ai_engine = engine  # type: ignore[attr-defined]
    try:
        yield harness
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_main_menu_has_the_ai_button_when_an_engine_is_wired(ai_admin: AdminHarness) -> None:
    mark = ai_admin.mark()
    await ai_admin.send_text(ADMIN_ID, "/menu")
    assert data("ai") in ai_admin.callback_data_in(ai_admin.calls_since(mark))


@pytest.mark.asyncio
async def test_main_menu_has_no_ai_button_without_an_engine(admin: Any) -> None:
    """``admin`` (conftest.py's shared fixture) builds the router with ai_engine=None
    (the default): the button must not appear, and the AI panel's own actions must fall
    through to the generic "expired button" handler rather than doing anything."""
    mark = admin.mark()
    await admin.send_text(ADMIN_ID, "/menu")
    assert data("ai") not in admin.callback_data_in(admin.calls_since(mark))
    mark2 = admin.mark()
    await admin.press(ADMIN_ID, data("ai"))
    assert any("منقضی" in t for t in texts(admin.calls_since(mark2)))


@pytest.mark.asyncio
async def test_non_admin_cannot_reach_the_ai_panel(ai_admin: AdminHarness) -> None:
    mark = ai_admin.mark()
    await ai_admin.press(STRANGER_ID, data("ai"))
    assert ai_admin.calls_since(mark) == []


@pytest.mark.asyncio
async def test_screen_shows_disabled_by_default_with_no_key(ai_admin: AdminHarness) -> None:
    mark = ai_admin.mark()
    await ai_admin.press(ADMIN_ID, data("ai"))
    calls = ai_admin.calls_since(mark)
    assert any("غیرفعال" in t and "ثبت نشده" in t for t in texts(calls))
    found = ai_admin.callback_data_in(calls)
    assert all(len(d.encode()) <= 64 for d in found)


@pytest.mark.asyncio
async def test_toggle_without_a_key_is_refused(ai_admin: AdminHarness) -> None:
    mark = ai_admin.mark()
    await ai_admin.press(ADMIN_ID, data("aitog"))
    settings = await ai_admin.db.get_ai_settings()
    assert settings.enabled is False
    assert any("کلید" in t for t in texts(ai_admin.calls_since(mark)))


@pytest.mark.asyncio
async def test_setting_a_key_encrypts_it_and_never_echoes_it_back(ai_admin: AdminHarness) -> None:
    secret = "sk-SENTINEL-TEST-KEY-abcdef"
    mark = ai_admin.mark()
    await ai_admin.press(ADMIN_ID, data("aikey"))
    await ai_admin.send_text(ADMIN_ID, secret)
    calls = ai_admin.calls_since(mark)
    assert all(secret not in t for t in texts(calls)), "the raw key must never be echoed back"

    settings = await ai_admin.db.get_ai_settings()
    assert settings.encrypted_api_key is not None
    assert settings.encrypted_api_key != secret
    assert decrypt(ai_admin.ai_engine._get_fernet(), settings.encrypted_api_key) == secret


@pytest.mark.asyncio
async def test_set_key_then_toggle_enables(ai_admin: AdminHarness) -> None:
    await ai_admin.press(ADMIN_ID, data("aikey"))
    await ai_admin.send_text(ADMIN_ID, "sk-another-test-key")
    await ai_admin.press(ADMIN_ID, data("aitog"))
    settings = await ai_admin.db.get_ai_settings()
    assert settings.enabled is True


@pytest.mark.asyncio
async def test_clear_key_disables_and_removes_it(ai_admin: AdminHarness) -> None:
    await ai_admin.press(ADMIN_ID, data("aikey"))
    await ai_admin.send_text(ADMIN_ID, "sk-to-be-cleared")
    await ai_admin.press(ADMIN_ID, data("aitog"))
    await ai_admin.press(ADMIN_ID, data("aikeyclr"))
    settings = await ai_admin.db.get_ai_settings()
    assert settings.enabled is False
    assert settings.encrypted_api_key is None


@pytest.mark.asyncio
async def test_provider_selection_is_validated(ai_admin: AdminHarness) -> None:
    await ai_admin.press(ADMIN_ID, data("aiprov", "openai"))
    assert (await ai_admin.db.get_ai_settings()).provider == "openai"
    mark = ai_admin.mark()
    await ai_admin.press(ADMIN_ID, data("aiprov", "not-a-provider"))
    assert (await ai_admin.db.get_ai_settings()).provider == "openai"  # unchanged
    assert any("نامعتبر" in t for t in texts(ai_admin.calls_since(mark)))


@pytest.mark.asyncio
async def test_threshold_preset_buttons_are_saved(ai_admin: AdminHarness) -> None:
    await ai_admin.press(ADMIN_ID, data("aithr", "0.85"))
    assert (await ai_admin.db.get_ai_settings()).confidence_threshold == 0.85


@pytest.mark.asyncio
async def test_system_prompt_text_input_and_clear(ai_admin: AdminHarness) -> None:
    await ai_admin.press(ADMIN_ID, data("aiprompt"))
    await ai_admin.send_text(ADMIN_ID, "Be warm and concise.")
    assert (await ai_admin.db.get_ai_settings()).system_prompt == "Be warm and concise."
    await ai_admin.press(ADMIN_ID, data("aipromptclr"))
    assert (await ai_admin.db.get_ai_settings()).system_prompt == ""


@pytest.mark.asyncio
async def test_test_connection_button_reports_failure_without_a_key(ai_admin: AdminHarness) -> None:
    mark = ai_admin.mark()
    await ai_admin.press(ADMIN_ID, data("aitest"))
    assert any("ثبت نشده" in t or "⚠️" in t for t in texts(ai_admin.calls_since(mark)))
