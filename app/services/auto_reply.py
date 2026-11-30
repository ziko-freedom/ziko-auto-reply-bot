"""At-most-once Telegram Business auto-reply engine.

Uses the Module 1 delivery-token contract. No message bodies are persisted or logged.
"""
from __future__ import annotations

import asyncio
import logging
import re
from enum import Enum
from typing import Any

from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from aiogram.types import ReplyParameters

from app import schedule, templates
from app.logging_setup import set_stage
from app.models import DeliveryOutcome, OwnerSettings, ReplyStep

MAX_MESSAGE_LENGTH = 4096  # Telegram sendMessage text limit
DEFAULT_CONTACT_NAME = "دوست عزیز"  # used when the contact has no first name
DEFAULT_STEP_DELAY = 1.0  # seconds between the parts of one reply
# Rate-limit auto-retry (opt-in, see ZIKO_RATE_LIMIT_AUTO_RETRY in app/main.py /
# app/tenant_bots.py): bounds on the automatic recovery scheduled after a Telegram
# TelegramRetryAfter. Keeps the feature from ever hanging or storming retries.
DEFAULT_MAX_RETRY_AFTER_SECONDS = 30
MAX_AUTO_RATE_LIMIT_RETRIES = 1
_PLACEHOLDER = re.compile(r"\{(name|time|date|owner)\}")

logger = logging.getLogger("ziko.auto_reply")


def _error_detail(exc: BaseException) -> str:
    """Only the exception type. Telegram's description echoes the message text, so it is never logged."""
    return type(exc).__name__


def _retry_after_seconds(exc: TelegramRetryAfter) -> int:
    """Telegram's requested cooldown, defensively coerced (never negative, never non-numeric)."""
    try:
        return max(0, int(exc.retry_after))
    except (TypeError, ValueError, AttributeError):
        return 0


class ReplyOutcome(str, Enum):
    SENT = "sent"
    ALREADY_REPLIED = "already_replied"
    DUPLICATE_EVENT = "duplicate_event"
    IGNORED = "ignored"
    FAILED = "failed"
    UNCERTAIN = "uncertain"
    PARTIAL = "partial"  # some parts were delivered, a later part failed; never retried


class BusinessMessageEngine:
    """Business message processor. sender must expose aiogram Bot.send_message."""

    def __init__(
        self, *, db: Any, sender: Any, settings: Any,
        auto_retry_rate_limit: bool = False,
        max_retry_after_seconds: int = DEFAULT_MAX_RETRY_AFTER_SECONDS,
        ai_engine: Any = None,
    ) -> None:
        """
        Args:
            auto_retry_rate_limit: Opt-in (default off, so existing deployments and tests
                keep today's behaviour exactly). When True, a ``TelegramRetryAfter`` with no
                parts delivered schedules ONE bounded, best-effort automatic retry after
                Telegram's own cooldown, so the contact does not have to send a second
                message to be answered. The original reservation is still completed as
                ``REJECTED`` immediately (the claim is never held while sleeping); the retry
                is a brand new ``claim_reply`` attempt, so it is subject to every existing
                safety gate (session still active, connection still enabled, schedule, etc.)
                exactly like a message-triggered retry would be.
            max_retry_after_seconds: Upper bound on the ``retry_after`` Telegram reports
                before auto-retry is skipped (a large value likely means sustained throttling,
                not a brief blip; let a later real message retry instead of holding a task
                open for minutes).
            ai_engine: Optional ``app.ai.engine.AIReplyEngine``. None (default) means the AI
                subsystem is entirely absent from this bot -- the rule-based reply is used
                exactly as before, with no behaviour change and no per-message overhead
                (not even a settings read). When given, its own stored, per-bot
                ``enabled``/API-key settings still gate every call (see AIReplyEngine).
        """
        self.db, self.sender, self.settings = db, sender, settings
        self.ai_engine = ai_engine
        self.step_delay = DEFAULT_STEP_DELAY
        self._connection_lock = asyncio.Lock()
        self._sleep = asyncio.sleep  # injectable: tests run the typing pause instantly
        self._auto_retry_rate_limit = bool(auto_retry_rate_limit)
        self._max_retry_after_seconds = max(1, int(max_retry_after_seconds))
        # At most one scheduled retry per (connection, chat, session); never stacked.
        self._rate_limit_retries: dict[tuple[str, int, str], asyncio.Task[None]] = {}

    async def _behaviour(self) -> Any:
        """The owner's schedule/typing settings, or None (older storage or a read error).

        None means "behave like earlier releases": always reply, no typing pause."""
        getter = getattr(self.db, "get_reply_behaviour", None)
        if getter is None:
            logger.warning("Storage has no reply schedule; typing pause disabled")
            return None
        # v1.6.1: one retry. A single busy read used to silently drop the typing pause.
        for attempt in (1, 2):
            try:
                return await getter()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if attempt == 1:
                    await asyncio.sleep(0.3)
                    continue
                logger.warning("Reply schedule unavailable (%s); replying without typing pause",
                               _error_detail(exc), exc_info=True)
        return None

    async def _typing(self, *, chat_id: int, connection_id: str, seconds: float, action: str) -> None:
        """Show "typing…" (or "choosing a sticker…") for ``seconds``, as the owner's account.

        Best effort: a refused chat action never stops the reply. Telegram clears the
        indicator after about 5 s, so it is renewed for longer pauses."""
        remaining = float(seconds)
        warned = False
        while remaining > 0:
            send_action = getattr(self.sender, "send_chat_action", None)
            if send_action is not None:
                try:
                    await send_action(chat_id=chat_id, action=action, business_connection_id=connection_id)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if not warned:  # v1.6.1: visible in the logs (was debug-only)
                        logger.warning("Chat action not shown %s", _error_detail(exc))
                        warned = True
            step = min(remaining, schedule.TYPING_REFRESH)
            await self._sleep(step)
            remaining -= step

    async def handle_business_connection(self, connection: Any) -> None:
        """Persist only a connection whose owner is explicitly allow-listed.

        Telegram's ``BusinessConnection.user.id`` is the canonical owner ID.
        ``user_chat_id`` is used only as a compatibility fallback when a
        reduced/test update object omits ``user.id``; it identifies the private
        chat of the user who connected the bot. Missing or malformed identity
        always fails closed.
        """
        set_stage("VALIDATE_UPDATE")
        user = getattr(connection, "user", None)
        raw_owner_id = getattr(user, "id", None)
        if raw_owner_id is None:
            raw_owner_id = getattr(connection, "user_chat_id", None)
        if isinstance(raw_owner_id, bool):
            logger.warning("Ignoring business connection with invalid owner identity")
            return
        set_stage("PERMISSION_CHECK")
        configured_owner_id = getattr(self.settings, "business_owner_id", None)
        if isinstance(raw_owner_id, bool) or isinstance(configured_owner_id, bool):
            logger.warning("Ignoring business connection with invalid owner identity")
            return
        try:
            owner_id = int(raw_owner_id)
            expected_owner_id = int(configured_owner_id)
        except (TypeError, ValueError):
            logger.warning("Ignoring business connection: BUSINESS_OWNER_ID is missing or invalid")
            return
        if owner_id <= 0 or expected_owner_id <= 0 or owner_id != expected_owner_id:
            logger.warning("Ignoring business connection from non-owner")
            return

        connection_id = getattr(connection, "id", None)
        if not isinstance(connection_id, str) or not connection_id.strip():
            logger.warning("Ignoring business connection with invalid connection ID")
            return

        rights = getattr(connection, "rights", None)
        # Telegram's optional/missing rights object must never inherit an old
        # grant. Only an explicit True authorizes replying.
        can_reply = getattr(rights, "can_reply", False) is True
        is_enabled = getattr(connection, "is_enabled", False) is True
        set_stage("DATABASE_SAVE")
        await self.db.save_business_connection(
            connection_id, is_enabled, can_reply, owner_id
        )
        logger.info("Business connection saved enabled=%s can_reply=%s", is_enabled, can_reply)

    async def _send_step(
        self, step: ReplyStep, *, chat_id: int, connection_id: str,
        reply_to: int | None, context: dict[str, str],
    ) -> Any:
        """Send one reply part. Only the first part quotes the incoming message."""
        reply_parameters = ReplyParameters(message_id=reply_to) if reply_to is not None else None
        if step.kind == "sticker":
            return await self.sender.send_sticker(
                chat_id=chat_id, sticker=step.content,
                business_connection_id=connection_id, reply_parameters=reply_parameters,
            )
        text = render_template(step.content, context)[:MAX_MESSAGE_LENGTH]
        return await self.sender.send_message(
            chat_id=chat_id, text=text,
            business_connection_id=connection_id, reply_parameters=reply_parameters,
        )

    async def _finish(
        self, connection_id: str, chat_id: int, session_id: str, token: str,
        outcome: DeliveryOutcome, parts: int, *, message_id: int | None = None,
        error: str | None = None,
    ) -> None:
        set_stage("DATABASE_SAVE")
        await self.db.complete_reply(
            connection_id=connection_id, chat_id=chat_id, session_id=session_id,
            claim_token=token, outcome=outcome, telegram_message_id=message_id,
            error=error, parts_sent=parts,
        )

    async def handle_business_message(self, message: Any) -> ReplyOutcome:
        outcome = await self._handle_business_message(message)
        if outcome is ReplyOutcome.SENT:
            logger.info("Business auto-reply finished outcome=%s", outcome.value)
        else:
            logger.debug("Business message finished outcome=%s", outcome.value)
        return outcome

    async def _handle_business_message(self, message: Any) -> ReplyOutcome:
        set_stage("VALIDATE_UPDATE")
        connection_id = getattr(message, "business_connection_id", None)
        chat = getattr(message, "chat", None)
        sender = getattr(message, "from_user", None)
        if not connection_id or chat is None or getattr(chat, "type", None) != "private":
            return ReplyOutcome.IGNORED
        if (
            getattr(message, "edit_date", None) is not None
            or sender is None
            or getattr(sender, "is_bot", False)
            or getattr(sender, "id", None) is None
            or getattr(chat, "id", None) is None
            or getattr(message, "message_id", None) is None
        ):
            return ReplyOutcome.IGNORED

        set_stage("PERMISSION_CHECK")
        # The incoming update's connection ID is not proof of authorization.
        # A persisted, matching Telegram Business connection is mandatory.
        connection = await self.db.get_business_connection()
        if connection is None:
            return ReplyOutcome.IGNORED
        if connection.connection_id != connection_id:
            return ReplyOutcome.IGNORED
        if not connection.is_enabled or not connection.can_reply:
            return ReplyOutcome.IGNORED
        if (int(chat.id) == connection.owner_user_id or int(chat.id) in self.settings.admin_ids
                or int(sender.id) == connection.owner_user_id
                or int(sender.id) in self.settings.admin_ids):
            return ReplyOutcome.IGNORED

        set_stage("STATUS_LOAD")
        state = await self.db.get_app_state()
        if not state.enabled or not state.session_id or not state.active_status_key:
            return ReplyOutcome.IGNORED

        set_stage("DEDUPE_CLAIM")
        # Deduplicate before claiming; message text is intentionally never retained.
        if not await self.db.claim_inbound_event(connection_id, int(chat.id), int(message.message_id)):
            return ReplyOutcome.DUPLICATE_EVENT
        status = await self.db.get_status(state.active_status_key)
        if status is None or not status.reply_text.strip() or len(status.reply_text) > 4096:
            return ReplyOutcome.IGNORED

        # Policy gates run before any reservation, so refused messages leave no delivery row.
        owner = await self.db.get_owner_settings()
        now = datetime.now(UTC)
        if not status.is_active:
            return ReplyOutcome.IGNORED
        if await self.db.is_reply_exception(int(chat.id)):
            return ReplyOutcome.IGNORED

        # VIP contacts (basic CRM, v1.9) are exempt from three status-level gates below:
        # the status's own hour window, its minimum reply interval, and the typing pause.
        # The segment lookup is lazy and cached for this one message: it only runs the
        # first time one of those gates would otherwise have refused or delayed the
        # reply, and at most once even if more than one gate would have needed it -- a
        # bot that never configures an hour window, a minimum interval, or a typing pause
        # (or whose contact never hits any of them) pays zero extra queries per message.
        # This is the ONLY behavioural effect a segment has on auto-reply; see
        # app/handlers/contacts_panel.py and SECURITY.md 3b.
        vip_checked = False
        is_vip = False

        async def _vip() -> bool:
            nonlocal vip_checked, is_vip
            if not vip_checked:
                vip_checked = True
                segment_getter = getattr(self.db, "get_contact_segment", None)
                if segment_getter is not None:
                    try:
                        is_vip = await segment_getter(int(chat.id)) == "vip"
                    except Exception:
                        logger.warning("Contact segment unavailable; applying the normal gates",
                                       exc_info=True)
            return is_vip

        if not _hour_allowed(now, owner.timezone, status.active_from_hour, status.active_to_hour):
            if not await _vip():
                return ReplyOutcome.IGNORED
        if status.min_interval_seconds and not await _vip():
            last = await self.db.last_reply_sent_at(connection_id, int(chat.id))
            if last is not None and (now - last).total_seconds() < status.min_interval_seconds:
                return ReplyOutcome.IGNORED
        behaviour = await self._behaviour()
        if behaviour is not None:
            allowed, reason = schedule.reply_allowed(behaviour, now, owner.timezone)
            if not allowed:
                logger.debug("Auto-reply skipped by schedule reason=%s", reason)
                return ReplyOutcome.IGNORED
        typing_delay = int(getattr(behaviour, "typing_delay", 0) or 0)
        if typing_delay and await _vip():
            typing_delay = 0
        logger.info("Reply behaviour typing_delay=%ss mode=%s", typing_delay,
                    getattr(behaviour, "mode", "unavailable") if behaviour is not None else "unavailable")

        return await self._claim_and_send(
            connection_id=connection_id, chat_id=int(chat.id), session_id=state.session_id,
            status=status, message=message, owner=owner, now=now, typing_delay=typing_delay,
        )

    async def _claim_and_send(
        self, *, connection_id: str, chat_id: int, session_id: str, status: Any,
        message: Any, owner: OwnerSettings, now: datetime, typing_delay: int,
        retry_count: int = 0,
    ) -> ReplyOutcome:
        """Claim the single reply slot for ``session_id`` and send it.

        Shared by the normal inbound-message path and a scheduled rate-limit retry
        (``retry_count`` > 0, see ``_maybe_schedule_rate_limit_retry``): ``claim_reply``
        re-validates the live session, connection and lease exactly as it would for a brand
        new message, so every existing at-most-once guarantee applies to a retry unchanged.
        """
        set_stage("REPLY_CLAIM")
        token = await self.db.claim_reply(connection_id, chat_id, session_id)
        if token is None:
            return ReplyOutcome.ALREADY_REPLIED

        if typing_delay:
            # Before RECHECK: if the owner switches auto-reply off during the pause, the
            # claim is released and nothing is sent. Nothing was sent yet, so a
            # cancellation here may safely release the claim too.
            set_stage("TYPING")
            first = (await self.db.list_reply_steps(status.key) or [ReplyStep(1, "text", status.reply_text)])[0]
            try:
                await self._typing(
                    chat_id=chat_id, connection_id=connection_id,
                    seconds=schedule.typing_seconds(typing_delay, len(first.content)),
                    action="choose_sticker" if first.kind == "sticker" else "typing",
                )
            except asyncio.CancelledError:
                await asyncio.shield(self.db.release_reply(
                    connection_id=connection_id, chat_id=chat_id,
                    session_id=session_id, claim_token=token,
                ))
                raise

        set_stage("RECHECK")
        # Re-check state and connection after claim. If sending has not begun, release.
        latest = await self.db.get_app_state()
        latest_conn = await self.db.get_business_connection()
        if (not latest.enabled or latest.session_id != session_id or latest_conn is None
                or not latest_conn.is_enabled or not latest_conn.can_reply
                or latest_conn.connection_id != connection_id):
            await self.db.release_reply(
                connection_id=connection_id, chat_id=chat_id,
                session_id=session_id, claim_token=token,
            )
            return ReplyOutcome.IGNORED

        set_stage("SEND")
        steps = await self.db.list_reply_steps(status.key)
        if not steps:
            steps = [ReplyStep(1, "text", status.reply_text)]
        ai_used = False
        # Optional AI reply engine (v1.7), opt-in and off by default (see app/ai/engine.py).
        # Takes priority over rotation/status text when it returns a usable reply; never
        # attempted on a scheduled rate-limit retry (retry_count > 0) so that combining the
        # two opt-in features never doubles the AI provider cost for one customer message.
        if self.ai_engine is not None and retry_count == 0:
            customer_text = getattr(message, "text", None) or getattr(message, "caption", None)
            try:
                ai_reply = await self.ai_engine.maybe_generate(
                    db=self.db,
                    customer_text=customer_text if isinstance(customer_text, str) else None,
                    owner_name=owner.owner_name,
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning(
                    "AI reply engine failed unexpectedly; falling back to the rule-based reply",
                    exc_info=True,
                )
                ai_reply = None
            if ai_reply is not None and ai_reply.text:
                steps = [ReplyStep(1, "text", ai_reply.text[:MAX_MESSAGE_LENGTH])]
                ai_used = True
                logger.info("AI reply used provider=%s", ai_reply.provider)
        # Rotation (v1.5): chosen only now, after the claim, so a duplicate update can never
        # advance the sequence or change which variant this contact receives. Skipped when
        # the AI engine already produced the reply above.
        if not ai_used:
            picker = getattr(self.db, "next_reply_variant", None)
            if picker is not None:
                try:
                    variant = await picker(status.key)
                except Exception:
                    logger.warning("Reply rotation unavailable; using the status reply", exc_info=True)
                    variant = None
                if variant:
                    steps = [ReplyStep(1, "text", variant)]
        brand = None
        names = getattr(self.db, "get_brand_names", None)
        if names is not None:
            try:
                brand = await names()
            except Exception:
                logger.warning("Store names unavailable; using the owner name", exc_info=True)
        context = _template_context(message, owner, now, brand)
        reply_to = int(message.message_id) if status.reply_mode == "reply" else None
        delivered = 0
        last_message_id: int | None = None
        try:
            for index, step in enumerate(steps):
                if index and typing_delay:
                    await self._typing(
                        chat_id=chat_id, connection_id=connection_id,
                        seconds=max(self.step_delay, schedule.typing_seconds(typing_delay, len(step.content)) / 2),
                        action="choose_sticker" if step.kind == "sticker" else "typing",
                    )
                elif index:
                    await asyncio.sleep(self.step_delay)
                sent = await self._send_step(
                    step, chat_id=chat_id, connection_id=connection_id,
                    reply_to=reply_to if index == 0 else None, context=context,
                )
                delivered += 1
                last_message_id = getattr(sent, "message_id", None)
        except TelegramRetryAfter as exc:
            retry_after = _retry_after_seconds(exc)
            if delivered == 0:
                await self._finish(connection_id, chat_id, session_id, token,
                                   DeliveryOutcome.REJECTED, 0,
                                   error=f"rate_limited retry_after={retry_after}")
                logger.warning("Auto-reply rejected by Telegram rate limit retry_after=%ss retries=0",
                               retry_after)
                # Opt-in only (see __init__); default behaviour is unchanged: the row is
                # REJECTED and retryable, exactly as for any other confirmed rejection, and
                # only a later customer message claims it again.
                self._maybe_schedule_rate_limit_retry(
                    connection_id=connection_id, chat_id=chat_id, session_id=session_id,
                    status=status, message=message, owner=owner,
                    retry_after=retry_after, retry_count=retry_count,
                )
                return ReplyOutcome.FAILED
            await self._finish(connection_id, chat_id, session_id, token,
                               DeliveryOutcome.PARTIAL, delivered,
                               error=f"rate_limited retry_after={retry_after}")
            logger.warning("Auto-reply partially sent parts=%s then rate-limited retries=0", delivered)
            return ReplyOutcome.PARTIAL
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            if delivered == 0:
                await self._finish(connection_id, chat_id, session_id, token,
                                   DeliveryOutcome.REJECTED, 0, error=_error_detail(exc))
                logger.warning("Auto-reply rejected by Telegram %s retries=0", _error_detail(exc))
                return ReplyOutcome.FAILED
            await self._finish(connection_id, chat_id, session_id, token,
                               DeliveryOutcome.PARTIAL, delivered, error=_error_detail(exc))
            logger.warning("Auto-reply partially sent parts=%s then rejected %s retries=0",
                           delivered, _error_detail(exc))
            return ReplyOutcome.PARTIAL
        except asyncio.CancelledError:
            # Once a send call has started, cancellation is ambiguous.
            outcome = DeliveryOutcome.UNCERTAIN if delivered == 0 else DeliveryOutcome.PARTIAL
            await asyncio.shield(self._finish(connection_id, chat_id, session_id,
                                              token, outcome, delivered,
                                              error="cancelled_during_send"))
            logger.warning("Auto-reply cancelled during send parts=%s retries=0", delivered)
            raise
        except Exception as exc:  # timeout/network/unknown => do not risk duplicate
            outcome = DeliveryOutcome.UNCERTAIN if delivered == 0 else DeliveryOutcome.PARTIAL
            await self._finish(connection_id, chat_id, session_id, token,
                               outcome, delivered, error=_error_detail(exc))
            logger.warning("Auto-reply outcome %s; not retried %s parts=%s retries=0",
                           outcome.value, _error_detail(exc), delivered)
            return ReplyOutcome.UNCERTAIN if delivered == 0 else ReplyOutcome.PARTIAL

        await self._finish(connection_id, chat_id, session_id, token,
                           DeliveryOutcome.SENT, delivered, message_id=last_message_id)
        return ReplyOutcome.SENT

    def _maybe_schedule_rate_limit_retry(
        self, *, connection_id: str, chat_id: int, session_id: str, status: Any,
        message: Any, owner: OwnerSettings, retry_after: int, retry_count: int,
    ) -> None:
        """Best-effort automatic recovery from a Telegram rate limit. Opt-in; see __init__.

        The reservation above was already completed as REJECTED -- this never holds a claim
        while waiting, matching the existing rule that a retry_after is never slept on while
        a claim is held. It only schedules a brand new ``claim_reply`` attempt after
        Telegram's own cooldown, so a contact does not have to send a second message to be
        answered. Bounded by MAX_AUTO_RATE_LIMIT_RETRIES and max_retry_after_seconds, and at
        most one outstanding retry per reservation, so this can never hang a task forever or
        storm retries.
        """
        if not self._auto_retry_rate_limit or retry_count >= MAX_AUTO_RATE_LIMIT_RETRIES:
            return
        if retry_after > self._max_retry_after_seconds:
            logger.info(
                "Rate-limit retry_after=%ss exceeds the configured bound (%ss); "
                "not retried automatically", retry_after, self._max_retry_after_seconds,
            )
            return
        key = (connection_id, chat_id, session_id)
        existing = self._rate_limit_retries.get(key)
        if existing is not None and not existing.done():
            return  # a retry for this exact reservation is already scheduled
        task = asyncio.create_task(
            self._run_rate_limit_retry(
                key, status=status, message=message, owner=owner,
                delay=retry_after, retry_count=retry_count + 1,
            ),
            name=f"ziko-rate-limit-retry-{chat_id}",
        )
        self._rate_limit_retries[key] = task
        task.add_done_callback(
            lambda t, k=key: (
                self._rate_limit_retries.pop(k, None) if self._rate_limit_retries.get(k) is t else None
            )
        )

    async def _run_rate_limit_retry(
        self, key: tuple[str, int, str], *, status: Any, message: Any,
        owner: OwnerSettings, delay: int, retry_count: int,
    ) -> None:
        connection_id, chat_id, session_id = key
        try:
            await self._sleep(delay)
        except asyncio.CancelledError:
            return
        set_stage("RATE_LIMIT_RETRY")
        try:
            await self._claim_and_send(
                connection_id=connection_id, chat_id=chat_id, session_id=session_id,
                status=status, message=message, owner=owner, now=datetime.now(UTC),
                typing_delay=0, retry_count=retry_count,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Scheduled rate-limit retry failed", exc_info=True)

    async def aclose(self) -> None:
        """Cancel every pending scheduled rate-limit retry. Call during graceful shutdown."""
        tasks = list(self._rate_limit_retries.values())
        self._rate_limit_retries.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


def render_template(content: str, context: dict[str, str]) -> str:
    """Fill reply variables via app.templates (single pass, safe fallbacks).

    v1.5: unknown or empty variables use a Persian fallback, and nothing shaped like
    ``{...}`` is ever sent to a customer. v1.4 variables behave exactly as before.
    """
    return templates.render(content, context)


def _template_context(message: Any, owner: OwnerSettings, now_utc: datetime,
                      brand: dict[str, str] | None = None) -> dict[str, str]:
    local = now_utc.astimezone(ZoneInfo(owner.timezone))
    first_name = str(getattr(getattr(message, "from_user", None), "first_name", "") or "").strip()
    # The customer's text is used ONLY to spot an order number they typed; it is never
    # stored or logged (privacy rule of this module).
    text = getattr(message, "text", None) or getattr(message, "caption", None)
    return {
        "name": first_name[:64] or DEFAULT_CONTACT_NAME,
        "customer_name": first_name[:64],
        "time": local.strftime("%H:%M"),
        "date": local.strftime("%Y-%m-%d"),
        "owner": owner.owner_name,
        # v1.6: own settings; empty falls back to the owner name (the 1.5 behaviour), and
        # an empty owner name falls back to templates' Persian default ("فروشگاه ما").
        "store_name": (brand or {}).get("store_name") or owner.owner_name,
        "support_name": (brand or {}).get("support_name") or owner.owner_name,
        "order_id": templates.extract_order_id(text if isinstance(text, str) else None),
    }


def _hour_allowed(now_utc: datetime, timezone: str, start: int | None, end: int | None) -> bool:
    """True inside the local [start, end) window; windows may cross midnight."""
    if start is None or end is None:
        return True
    hour = now_utc.astimezone(ZoneInfo(timezone)).hour
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def create_engine(
    *, db: Any, sender: Any, settings: Any,
    auto_retry_rate_limit: bool = False,
    max_retry_after_seconds: int = DEFAULT_MAX_RETRY_AFTER_SECONDS,
    ai_engine: Any = None,
) -> BusinessMessageEngine:
    return BusinessMessageEngine(
        db=db, sender=sender, settings=settings,
        auto_retry_rate_limit=auto_retry_rate_limit,
        max_retry_after_seconds=max_retry_after_seconds,
        ai_engine=ai_engine,
    )
