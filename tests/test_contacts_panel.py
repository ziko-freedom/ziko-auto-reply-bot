"""Owner panel "👥 یادداشت مخاطبین" through the real admin router (recording session, no
network). Always registered (unlike the AI panel), so the shared ``admin`` fixture is used
directly, following the same pattern as tests/test_schedule_panel.py.
"""
from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("aiogram")

from conftest import ADMIN_ID, STRANGER_ID  # noqa: E402

from app.keyboards.admin import AdminCB  # noqa: E402

CONTACT_CHAT_ID = 777001


def data(action: str, key: str = "") -> str:
    return AdminCB(action=action, key=key).pack()


def texts(calls: list[tuple[str, dict[str, Any]]]) -> list[str]:
    """Text of every SendMessage/EditMessageText AND AnswerCallbackQuery (toast/alert)
    call -- a refusal is shown to the admin as a callback alert (see
    app/handlers/contacts_panel.py's ``deps.answer(..., show_alert=True)`` calls), not as
    a new/edited message; a helper that only looked at the latter would never see it."""
    return [str(p.get("text", "")) for name, p in calls
            if name in ("SendMessage", "EditMessageText", "AnswerCallbackQuery")]


@pytest.mark.asyncio
async def test_advanced_panel_has_the_contacts_button(admin: Any) -> None:
    mark = admin.mark()
    await admin.press(ADMIN_ID, data("panel"))
    assert data("crm") in admin.callback_data_in(admin.calls_since(mark))


@pytest.mark.asyncio
async def test_non_admin_cannot_reach_the_contacts_panel(admin: Any) -> None:
    mark = admin.mark()
    await admin.press(STRANGER_ID, data("crm"))
    assert admin.calls_since(mark) == []


@pytest.mark.asyncio
async def test_empty_list_shows_a_placeholder(admin: Any) -> None:
    mark = admin.mark()
    await admin.press(ADMIN_ID, data("crm"))
    calls = admin.calls_since(mark)
    assert any("فهرست خالی" in t for t in texts(calls))
    found = admin.callback_data_in(calls)
    assert data("crmadd") in found
    assert all(len(d.encode()) <= 64 for d in found)


@pytest.mark.asyncio
async def test_add_contact_by_chat_id_then_set_label_and_note(admin: Any) -> None:
    await admin.press(ADMIN_ID, data("crmadd"))
    await admin.send_text(ADMIN_ID, str(CONTACT_CHAT_ID))
    contact = await admin.db.get_contact(CONTACT_CHAT_ID)
    assert contact is not None and contact.label == ""

    await admin.press(ADMIN_ID, data("crmlbl", str(CONTACT_CHAT_ID)))
    await admin.send_text(ADMIN_ID, "VIP")
    assert (await admin.db.get_contact(CONTACT_CHAT_ID)).label == "VIP"

    await admin.press(ADMIN_ID, data("crmnote", str(CONTACT_CHAT_ID)))
    await admin.send_text(ADMIN_ID, "Called about a refund")
    contact = await admin.db.get_contact(CONTACT_CHAT_ID)
    assert contact.label == "VIP"
    assert contact.note == "Called about a refund"


@pytest.mark.asyncio
async def test_re_adding_an_existing_contact_never_wipes_its_label(admin: Any) -> None:
    await admin.press(ADMIN_ID, data("crmadd"))
    await admin.send_text(ADMIN_ID, str(CONTACT_CHAT_ID))
    await admin.press(ADMIN_ID, data("crmlbl", str(CONTACT_CHAT_ID)))
    await admin.send_text(ADMIN_ID, "Loyal customer")

    await admin.press(ADMIN_ID, data("crmadd"))
    mark = admin.mark()
    await admin.send_text(ADMIN_ID, str(CONTACT_CHAT_ID))
    assert any("از قبل" in t for t in texts(admin.calls_since(mark)))
    assert (await admin.db.get_contact(CONTACT_CHAT_ID)).label == "Loyal customer"


@pytest.mark.asyncio
async def test_invalid_chat_id_is_refused(admin: Any) -> None:
    await admin.press(ADMIN_ID, data("crmadd"))
    mark = admin.mark()
    await admin.send_text(ADMIN_ID, "not-a-chat-id")
    assert any("عدد صحیح" in t for t in texts(admin.calls_since(mark)))


@pytest.mark.asyncio
async def test_label_over_the_length_limit_is_refused(admin: Any) -> None:
    await admin.press(ADMIN_ID, data("crmadd"))
    await admin.send_text(ADMIN_ID, str(CONTACT_CHAT_ID))
    await admin.press(ADMIN_ID, data("crmlbl", str(CONTACT_CHAT_ID)))
    mark = admin.mark()
    await admin.send_text(ADMIN_ID, "x" * 40)
    assert any("⚠️" in t for t in texts(admin.calls_since(mark)))
    assert (await admin.db.get_contact(CONTACT_CHAT_ID)).label == ""


@pytest.mark.asyncio
async def test_delete_contact_removes_it_from_the_list(admin: Any) -> None:
    await admin.press(ADMIN_ID, data("crmadd"))
    await admin.send_text(ADMIN_ID, str(CONTACT_CHAT_ID))
    await admin.press(ADMIN_ID, data("crmview", str(CONTACT_CHAT_ID)))
    await admin.press(ADMIN_ID, data("crmdel", str(CONTACT_CHAT_ID)))
    assert await admin.db.get_contact(CONTACT_CHAT_ID) is None


@pytest.mark.asyncio
async def test_forged_chat_id_on_view_is_refused(admin: Any) -> None:
    mark = admin.mark()
    await admin.press(ADMIN_ID, data("crmview", "not-a-number"))
    assert any("نامعتبر" in t for t in texts(admin.calls_since(mark)))
