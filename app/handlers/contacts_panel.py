"""Owner panel "👥 یادداشت مخاطبین": basic CRM — owner-authored notes, a short label and a
segment (normal / VIP / blocked) per contact, keyed by the numeric Telegram chat ID (same
convention as "🚫 استثناهای پاسخ").

Registered from create_admin_router, so the router-level AdminFilter (owner only, private
chat) guards every handler here, including the FSM-state message handler.

PRIVACY (see SECURITY.md section 3b): chat_id is the only field ever derived from
Telegram. label/note/segment are set by the owner about a contact whose numeric ID they
already know; nothing here is ever read from, or populated by, a contact's own messages.
This module never touches ``message.text`` of a Business message -- only of the owner's
own admin-panel input.

BEHAVIOURAL EFFECT (the only one in this feature, see app/services/auto_reply.py):
  * "blocked" -- identical to, and stored in, the existing reply_exceptions mechanism
    (app.storage.Database.is_reply_exception/add_reply_exception): no auto-reply ever.
  * "vip" -- exempt from a status's minimum reply interval (min_interval_seconds); every
    message gets a fresh reply regardless of how recently the contact was last answered.
  * "normal" (default) -- no change from pre-segment behaviour.
A label/note on its own has no behavioural effect; only the segment choice does.

Callback actions (AdminCB, key after the action):
  crm                        contact list
  crmadd                     add a new contact by chat ID (text input)
  crmview <chat_id>           view one contact
  crmlbl  <chat_id>           edit its label (text input, <=32 chars)
  crmnote <chat_id>           edit its note (text input, <=500 chars)
  crmseg  <chat_id>|<segment> set segment: normal | vip | blocked
  crmdel  <chat_id>           delete it
"""
from __future__ import annotations

import html
import logging
import re
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from app.keyboards.admin import AdminCB, contact_view_keyboard, contacts_keyboard
from app.storage import InvalidReplyTextError, StorageError

logger = logging.getLogger(__name__)

MAIN = "crm"
ADD = "crmadd"
VIEW = "crmview"
LABEL = "crmlbl"
NOTE = "crmnote"
DELETE = "crmdel"
SEGMENT = "crmseg"

_CHAT_ID_RE = re.compile(r"^-?\d{1,20}$")
NOTE_MAX = 500
LABEL_MAX = 32
_SEGMENTS = ("normal", "vip", "blocked")


class ContactsInput(StatesGroup):
    waiting = State()


def _esc(value: object) -> str:
    return html.escape(str(value), quote=False)


def _cancel_keyboard(back: str) -> InlineKeyboardMarkup:
    from app.keyboards.admin import _btn  # local import: a "private" helper by convention

    return InlineKeyboardMarkup(inline_keyboard=[[_btn("❌ انصراف", back)]])


_SEGMENT_PERSIAN = {"normal": "عادی", "vip": "⭐ VIP", "blocked": "🚫 مسدود"}


def list_view(contacts: list[Any]) -> tuple[str, InlineKeyboardMarkup]:
    text = (
        "👥 <b>یادداشت مخاطبین</b>\n\n"
        "<i>برچسب و یادداشت فقط برای خودتان است. بخش جداگانه هم تأثیر دارد: مخاطب VIP از "
        "«حداقل فاصله پاسخ» معاف می‌شود؛ مخاطب مسدود هیچ پاسخ خودکاری نمی‌گیرد (دقیقاً "
        "همان «🚫 استثناهای پاسخ»). چیزی از پیام‌های خود مخاطب اینجا ذخیره نمی‌شود.</i>\n\n"
        + ("\n".join(
            f"• <code>{_esc(c.chat_id)}</code> — {_esc(c.label) or '—'} ({_SEGMENT_PERSIAN[c.segment]})"
            for c in contacts)
           if contacts else "— فهرست خالی است —")
    )
    return text, contacts_keyboard(contacts)


def view_view(contact: Any) -> tuple[str, InlineKeyboardMarkup]:
    text = (
        f"👤 <b>مخاطب <code>{_esc(contact.chat_id)}</code></b>\n\n"
        f"بخش: <b>{_SEGMENT_PERSIAN[contact.segment]}</b>\n"
        f"برچسب: {_esc(contact.label) or '—'}\n"
        f"یادداشت: {_esc(contact.note) or '—'}"
    )
    return text, contact_view_keyboard(contact)


def register_contacts_handlers(router: Router, deps: Any) -> None:
    db = deps.db

    async def show_list(callback: CallbackQuery, note: str | None = None) -> None:
        contacts = await db.list_contacts()
        text, markup = list_view(contacts)
        await deps.edit(callback, text, markup)
        await deps.answer(callback, note)

    async def show_view(callback: CallbackQuery, chat_id: int, note: str | None = None) -> None:
        contact = await db.get_contact(chat_id)
        if contact is None:
            await deps.answer(callback, "این مخاطب دیگر در فهرست نیست.", show_alert=True)
            await show_list(callback)
            return
        text, markup = view_view(contact)
        await deps.edit(callback, text, markup)
        await deps.answer(callback, note)

    @router.callback_query(AdminCB.filter(F.action == MAIN))
    async def cb_main(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await show_list(callback)

    @router.callback_query(AdminCB.filter(F.action == ADD))
    async def cb_add(callback: CallbackQuery, state: FSMContext) -> None:
        await state.set_state(ContactsInput.waiting)
        await state.update_data(purpose="add")
        await deps.edit(
            callback,
            "➕ شناسه عددی تلگرام مخاطب را بفرستید.\nبرای انصراف /cancel.",
            _cancel_keyboard(MAIN),
        )
        await deps.answer(callback)

    @router.callback_query(AdminCB.filter(F.action == VIEW))
    async def cb_view(callback: CallbackQuery, callback_data: AdminCB, state: FSMContext) -> None:
        await state.clear()
        raw = callback_data.key or ""
        if not _CHAT_ID_RE.match(raw):
            await deps.answer(callback, "دکمه نامعتبر است.", show_alert=True)
            return
        await show_view(callback, int(raw))

    @router.callback_query(AdminCB.filter(F.action == SEGMENT))
    async def cb_segment(callback: CallbackQuery, callback_data: AdminCB, state: FSMContext) -> None:
        await state.clear()
        raw = callback_data.key or ""
        chat_id_part, _, segment = raw.partition("|")
        if not _CHAT_ID_RE.match(chat_id_part) or segment not in _SEGMENTS:
            await deps.answer(callback, "دکمه نامعتبر است.", show_alert=True)
            return
        await db.set_contact_segment(int(chat_id_part), segment)
        deps.log_action(callback.from_user.id, "contact_segment", segment)
        await show_view(callback, int(chat_id_part), "ذخیره شد")

    @router.callback_query(AdminCB.filter(F.action == LABEL))
    async def cb_label(callback: CallbackQuery, callback_data: AdminCB, state: FSMContext) -> None:
        raw = callback_data.key or ""
        if not _CHAT_ID_RE.match(raw):
            await deps.answer(callback, "دکمه نامعتبر است.", show_alert=True)
            return
        await state.set_state(ContactsInput.waiting)
        await state.update_data(purpose="label", chat_id=int(raw))
        await deps.edit(
            callback,
            f"✏️ برچسب کوتاه برای <code>{_esc(raw)}</code> بفرستید (حداکثر {LABEL_MAX} نویسه).",
            _cancel_keyboard(MAIN),
        )
        await deps.answer(callback)

    @router.callback_query(AdminCB.filter(F.action == NOTE))
    async def cb_note(callback: CallbackQuery, callback_data: AdminCB, state: FSMContext) -> None:
        raw = callback_data.key or ""
        if not _CHAT_ID_RE.match(raw):
            await deps.answer(callback, "دکمه نامعتبر است.", show_alert=True)
            return
        await state.set_state(ContactsInput.waiting)
        await state.update_data(purpose="note", chat_id=int(raw))
        await deps.edit(
            callback,
            f"📝 یادداشت برای <code>{_esc(raw)}</code> بفرستید (حداکثر {NOTE_MAX} نویسه).",
            _cancel_keyboard(MAIN),
        )
        await deps.answer(callback)

    @router.callback_query(AdminCB.filter(F.action == DELETE))
    async def cb_delete(callback: CallbackQuery, callback_data: AdminCB, state: FSMContext) -> None:
        await state.clear()
        raw = callback_data.key or ""
        if not _CHAT_ID_RE.match(raw):
            await deps.answer(callback, "دکمه نامعتبر است.", show_alert=True)
            return
        removed = await db.delete_contact(int(raw))
        if removed:
            deps.log_action(callback.from_user.id, "contact_delete", "")
        await show_list(callback, "حذف شد" if removed else "این مخاطب در فهرست نبود.")

    @router.message(ContactsInput.waiting)
    async def msg_input(message: Message, state: FSMContext) -> None:
        data = await state.get_data()
        purpose = data.get("purpose")
        raw = message.text or ""

        if purpose == "add":
            if not _CHAT_ID_RE.match(raw.strip()):
                await message.answer("⚠️ شناسه باید یک عدد صحیح باشد.", reply_markup=_cancel_keyboard(MAIN))
                return
            chat_id = int(raw.strip())
            await state.clear()
            existing = await db.get_contact(chat_id)
            if existing is None:
                # Only a brand-new row defaults to an empty label; re-adding an existing
                # contact must never wipe a label/note already written about them.
                await db.set_contact_label(chat_id, "")
                deps.log_action(message.from_user.id if message.from_user else 0, "contact_add", "")
            contact = await db.get_contact(chat_id)
            text, markup = view_view(contact)
            prefix = "✅ مخاطب افزوده شد." if existing is None else "ℹ️ این مخاطب از قبل در فهرست است."
            await message.answer(f"{prefix}\n\n{text}", reply_markup=markup)
            return

        chat_id = data.get("chat_id")
        if chat_id is None:
            await state.clear()
            await message.answer("⚠️ درخواست نامعتبر؛ دوباره از منو تلاش کنید.")
            return

        try:
            if purpose == "label":
                await db.set_contact_label(int(chat_id), raw)
            elif purpose == "note":
                await db.set_contact_note(int(chat_id), raw)
            else:
                await state.clear()
                return
        except (InvalidReplyTextError, StorageError) as exc:
            await message.answer(f"⚠️ {_esc(exc)}", reply_markup=_cancel_keyboard(MAIN))
            return

        await state.clear()
        deps.log_action(message.from_user.id if message.from_user else 0, f"contact_{purpose}", "")
        contact = await db.get_contact(int(chat_id))
        text, markup = view_view(contact)
        await message.answer(f"✅ ذخیره شد.\n\n{text}", reply_markup=markup)
