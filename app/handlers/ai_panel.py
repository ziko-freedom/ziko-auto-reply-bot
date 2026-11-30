"""Owner panel "🤖 هوش مصنوعی": optional AI reply engine configuration.

Registered from create_admin_router, so the router-level AdminFilter (owner only,
private chat) guards every handler here, including the FSM-state message handler.

The API key is never echoed back anywhere in this module, never logged, and the admin's
message containing it is deleted from the chat immediately after it is read (best
effort -- Telegram may refuse the delete, e.g. after 48h, which is not a concern here
since the key is read within seconds of being sent).

Callback actions (AdminCB, key after the action):
  ai                   main screen
  aitog                toggle enabled (requires a key to turn on)
  aiprov <name>        set provider: anthropic | openai | gemini
  aikey                start API key input (text, FSM)
  aikeyclr             clear the stored key (also disables)
  aithr  <value>       confidence threshold preset (e.g. "0.3", "0.6", "0.85")
  aiprompt             start system-prompt input (text, FSM)
  aipromptclr          clear the system prompt (falls back to the built-in default)
  aitest               test the current provider/key/model live
"""
from __future__ import annotations

import logging
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from app.keyboards.admin import AdminCB, _btn
from app.storage import InvalidReplyTextError, StorageError

logger = logging.getLogger(__name__)

MAIN = "ai"
TOGGLE = "aitog"
PROVIDER = "aiprov"
KEY_START = "aikey"
KEY_CLEAR = "aikeyclr"
THRESH = "aithr"
PROMPT_START = "aiprompt"
PROMPT_CLEAR = "aipromptclr"
TEST = "aitest"

_PROVIDERS = (("anthropic", "Claude (Anthropic)"), ("openai", "OpenAI"), ("gemini", "Gemini (Google)"))
_THRESHOLD_PRESETS = (("0.3", "آسان‌گیر"), ("0.6", "متوسط"), ("0.85", "سخت‌گیر"))
PROMPT_MAX = 2000


class AIInput(StatesGroup):
    waiting = State()


def _esc(value: object) -> str:
    import html
    return html.escape(str(value), quote=False)


def main_view(settings: Any, usage: Any) -> tuple[str, InlineKeyboardMarkup]:
    key_line = "✅ ثبت شده" if settings.encrypted_api_key else "❌ ثبت نشده"
    state_line = "🟢 فعال" if settings.enabled else "🔴 غیرفعال"
    prompt_preview = (_esc(settings.system_prompt[:120]) + ("…" if len(settings.system_prompt) > 120 else "")
                      if settings.system_prompt else "— (پیش‌فرض داخلی استفاده می‌شود)")
    text = (
        "🤖 <b>پاسخ‌دهی با هوش مصنوعی</b>\n\n"
        "<i>وقتی فعال باشد، پاسخ به مشتری با مدل هوش مصنوعی انتخابی ساخته می‌شود؛ در غیر این "
        "صورت یا در صورت خطا/عدم اطمینان کافی، دقیقاً همان پاسخ قانون‌محور قبلی ارسال می‌شود. "
        "متن پیام مشتری هرگز در دیتابیس ذخیره نمی‌شود؛ فقط لحظه‌ای برای ساخت پاسخ به سرویس "
        "هوش مصنوعی انتخابی ارسال می‌شود.</i>\n\n"
        f"وضعیت: <b>{state_line}</b>\n"
        f"ارائه‌دهنده: <b>{dict(_PROVIDERS).get(settings.provider, settings.provider)}</b>\n"
        f"کلید API: {key_line}\n"
        f"آستانه اطمینان: <b>{settings.confidence_threshold:.2f}</b>\n"
        f"دستورالعمل سیستمی: {prompt_preview}\n\n"
        f"📊 تماس‌ها: {usage.total_calls} · توکن: {usage.total_tokens} · خطا: {usage.total_failures}"
    )
    rows: list[list[Any]] = []
    rows.append([_btn(("✅ " if settings.enabled else "⏸ ") + ("غیرفعال‌سازی" if settings.enabled else "فعال‌سازی"),
                      TOGGLE)])
    rows.append([_btn(("✅ " if settings.provider == code else "") + label, PROVIDER, code)
                for code, label in _PROVIDERS])
    rows.append([_btn("🔑 ثبت/تغییر کلید API", KEY_START),
                *([_btn("🗑 حذف کلید", KEY_CLEAR)] if settings.encrypted_api_key else [])])
    rows.append([_btn(("✅ " if f"{settings.confidence_threshold:.2f}" == f"{float(v):.2f}" else "") + label,
                      THRESH, v) for v, label in _THRESHOLD_PRESETS])
    rows.append([_btn("✏️ دستورالعمل سیستمی", PROMPT_START),
                *([_btn("🗑 حذف دستورالعمل", PROMPT_CLEAR)] if settings.system_prompt else [])])
    rows.append([_btn("🧪 تست اتصال", TEST)])
    rows.append([_btn("🔙 بازگشت به منو", "menu")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def _cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_btn("❌ انصراف", MAIN)]])


def register_ai_handlers(router: Router, deps: Any, *, ai_engine: Any) -> None:
    db = deps.db

    async def show_main(callback: CallbackQuery, note: str | None = None) -> None:
        settings = await db.get_ai_settings()
        usage = await db.get_ai_usage()
        text, markup = main_view(settings, usage)
        await deps.edit(callback, text, markup)
        await deps.answer(callback, note)

    @router.callback_query(AdminCB.filter(F.action == MAIN))
    async def cb_main(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await show_main(callback)

    @router.callback_query(AdminCB.filter(F.action == TOGGLE))
    async def cb_toggle(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        settings = await db.get_ai_settings()
        try:
            await db.set_ai_enabled(not settings.enabled)
        except InvalidReplyTextError as exc:
            await deps.answer(callback, str(exc) if "کلید" in str(exc) else
                              "اول یک کلید API ثبت کنید.", show_alert=True)
            return
        deps.log_action(callback.from_user.id, "ai_enabled", str(not settings.enabled))
        await show_main(callback, "ذخیره شد")

    @router.callback_query(AdminCB.filter(F.action == PROVIDER))
    async def cb_provider(callback: CallbackQuery, callback_data: AdminCB, state: FSMContext) -> None:
        await state.clear()
        provider = callback_data.key or ""
        if provider not in dict(_PROVIDERS):
            await deps.answer(callback, "دکمه نامعتبر است.", show_alert=True)
            return
        await db.set_ai_provider(provider)
        deps.log_action(callback.from_user.id, "ai_provider", provider)
        await show_main(callback, "ذخیره شد")

    @router.callback_query(AdminCB.filter(F.action == THRESH))
    async def cb_thresh(callback: CallbackQuery, callback_data: AdminCB, state: FSMContext) -> None:
        await state.clear()
        raw = callback_data.key or ""
        if raw not in dict(_THRESHOLD_PRESETS):
            await deps.answer(callback, "دکمه نامعتبر است.", show_alert=True)
            return
        await db.set_ai_confidence_threshold(float(raw))
        deps.log_action(callback.from_user.id, "ai_threshold", raw)
        await show_main(callback, "ذخیره شد")

    @router.callback_query(AdminCB.filter(F.action == KEY_CLEAR))
    async def cb_key_clear(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await db.clear_ai_api_key()
        deps.log_action(callback.from_user.id, "ai_key_cleared", "")
        await show_main(callback, "کلید حذف شد و پاسخ‌دهی هوش مصنوعی غیرفعال شد")

    @router.callback_query(AdminCB.filter(F.action == PROMPT_CLEAR))
    async def cb_prompt_clear(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await db.set_ai_system_prompt("")
        deps.log_action(callback.from_user.id, "ai_prompt_cleared", "")
        await show_main(callback, "حذف شد")

    @router.callback_query(AdminCB.filter(F.action == KEY_START))
    async def cb_key_start(callback: CallbackQuery, state: FSMContext) -> None:
        await state.set_state(AIInput.waiting)
        await state.update_data(purpose="key")
        await deps.edit(
            callback,
            "🔑 کلید API ارائه‌دهنده انتخابی را در یک پیام جدا بفرستید.\n\n"
            "<i>این پیام بلافاصله پس از دریافت از چت حذف می‌شود و در هیچ لاگ یا پیامی "
            "دوباره نمایش داده نمی‌شود.</i>",
            _cancel_keyboard(),
        )
        await deps.answer(callback)

    @router.callback_query(AdminCB.filter(F.action == PROMPT_START))
    async def cb_prompt_start(callback: CallbackQuery, state: FSMContext) -> None:
        await state.set_state(AIInput.waiting)
        await state.update_data(purpose="prompt")
        await deps.edit(
            callback,
            f"✏️ دستورالعمل سیستمی جدید را بفرستید (حداکثر {PROMPT_MAX} نویسه).\n\n"
            "<i>این متن به مدل هوش مصنوعی می‌گوید چطور و با چه لحنی پاسخ بدهد. برای بازگشت "
            "به پیش‌فرض داخلی، آن را خالی از منوی قبلی حذف کنید.</i>",
            _cancel_keyboard(),
        )
        await deps.answer(callback)

    @router.callback_query(AdminCB.filter(F.action == TEST))
    async def cb_test(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await deps.answer(callback, "در حال تست اتصال…")
        ok, message = await ai_engine.test_connection(db=db)
        deps.log_action(callback.from_user.id, "ai_test_connection", "ok" if ok else "failed")
        settings = await db.get_ai_settings()
        usage = await db.get_ai_usage()
        text, markup = main_view(settings, usage)
        text += f"\n\n{'✅' if ok else '⚠️'} {_esc(message)}"
        await deps.edit(callback, text, markup)

    @router.message(AIInput.waiting)
    async def msg_input(message: Message, state: FSMContext) -> None:
        data = await state.get_data()
        purpose = data.get("purpose")
        raw = message.text or ""
        # The key (and the message that carried it) must never linger in the chat history.
        delete_after = purpose == "key"
        try:
            if purpose == "key":
                value = raw.strip()
                if not value or len(value) > 500:
                    await message.answer("⚠️ کلید نامعتبر است.", reply_markup=_cancel_keyboard())
                    return
                encrypted = ai_engine.encrypt_api_key(value)
                await db.set_ai_api_key(encrypted)
                await state.clear()
                await message.answer(
                    "✅ کلید API ذخیره شد (رمزنگاری‌شده). برای فعال‌سازی، از منوی قبلی روی "
                    "«فعال‌سازی» بزنید.",
                )
            elif purpose == "prompt":
                value = raw.strip()
                if len(value) > PROMPT_MAX:
                    await message.answer(f"⚠️ حداکثر {PROMPT_MAX} نویسه مجاز است.",
                                        reply_markup=_cancel_keyboard())
                    return
                await db.set_ai_system_prompt(value)
                await state.clear()
                await message.answer("✅ ذخیره شد.")
            else:
                await state.clear()
                await message.answer("⚠️ درخواست نامعتبر؛ دوباره از منو تلاش کنید.")
        except (InvalidReplyTextError, StorageError) as exc:
            await message.answer(f"⚠️ {_esc(exc)}", reply_markup=_cancel_keyboard())
            return
        finally:
            if delete_after:
                try:
                    await message.delete()
                except Exception:
                    logger.info("Could not delete the admin's API-key message (non-fatal)")
