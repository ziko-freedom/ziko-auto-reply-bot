"""aiogram Telegram Business update router."""
from __future__ import annotations

import logging
from typing import Any

from aiogram import Bot, Router
from aiogram.types import BusinessConnection, Message

from app.logging_setup import operation
from app.services.auto_reply import BusinessMessageEngine

logger = logging.getLogger("ziko.business")


def create_business_router(
    db: Any, settings: Any, *, service: Any = None,
    auto_retry_rate_limit: bool = False,
    max_retry_after_seconds: int = 30,
    ai_engine: Any = None,
) -> Router:
    """Build the Business update router.

    ``auto_retry_rate_limit`` / ``max_retry_after_seconds``: forwarded to
    ``BusinessMessageEngine`` (opt-in bounded automatic retry after a Telegram
    rate limit; see its docstring). Ignored when ``service`` is given directly.
    ``ai_engine``: optional ``app.ai.engine.AIReplyEngine`` instance, also forwarded
    (see ``BusinessMessageEngine.__init__``); None (default) keeps this bot's
    behaviour exactly as it was before the AI reply engine existed.
    The engine is attached to the returned router as ``.engine`` so the caller
    can call ``await router.engine.aclose()`` during graceful shutdown to cancel
    any retry it has scheduled.
    """
    engine = service or BusinessMessageEngine(
        db=db, sender=None, settings=settings,
        auto_retry_rate_limit=auto_retry_rate_limit,
        max_retry_after_seconds=max_retry_after_seconds,
        ai_engine=ai_engine,
    )
    router = Router(name="business")
    router.engine = engine  # type: ignore[attr-defined]

    @router.business_connection()
    async def on_business_connection(connection: BusinessConnection) -> None:
        with operation("BUSINESS_CONNECT", logger):
            await engine.handle_business_connection(connection)

    @router.business_message()
    async def on_business_message(message: Message, bot: Bot) -> None:
        if getattr(engine, "sender", None) is None:
            engine.sender = bot
        with operation("BUSINESS_MESSAGE", logger):
            await engine.handle_business_message(message)

    return router
