"""Opt-in bounded automatic retry after a Telegram rate limit (ZIKO_RATE_LIMIT_AUTO_RETRY).

Default (flag off) behaviour is unchanged and already covered by
test_business_handler.py::test_confirmed_api_rejection_is_recorded_as_rejected_and_retried_later
(kind="retry_after"): this file only exercises the new opt-in path, so it can never weaken
that existing regression test.

Telegram is never contacted: the sender is a recording fake that can raise on chosen calls.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.exceptions import TelegramRetryAfter
from aiogram.methods import SendMessage
from conftest import ADMIN_ID, CONN_ID, CONTACT_ID, OWNER_ID, make_message

from app.services.auto_reply import BusinessMessageEngine, ReplyOutcome
from app.storage import Database

pytestmark = pytest.mark.asyncio


def _retry_after(seconds: int = 5) -> TelegramRetryAfter:
    return TelegramRetryAfter(
        method=SendMessage(chat_id=CONTACT_ID, text="x"), message="flood", retry_after=seconds,
    )


class RecordingSender:
    """Records every call. ``plan`` lists per-call results: None = ok, or an exception to raise."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.plan: list[BaseException | None] = []

    async def send_message(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        outcome = self.plan.pop(0) if self.plan else None
        if outcome is not None:
            raise outcome
        return SimpleNamespace(message_id=700 + len(self.calls))

    async def send_sticker(self, **kwargs: Any) -> SimpleNamespace:  # pragma: no cover - unused here
        return await self.send_message(**kwargs)


class Harness:
    """Direct ``BusinessMessageEngine`` construction: the shared ``armed``/``harness``
    fixtures only forward (db=, sender=, settings=) and cannot exercise the new opt-in
    kwargs, so this mirrors tests/test_phase4_replies.py's own Harness instead."""

    def __init__(self, tmp_path: Path, **engine_kwargs: Any) -> None:
        self.db = Database(tmp_path / "rate-limit.sqlite3")
        self.sender = RecordingSender()
        settings = SimpleNamespace(admin_ids=frozenset({ADMIN_ID}), business_owner_id=OWNER_ID)
        self.engine = BusinessMessageEngine(db=self.db, sender=self.sender, settings=settings,
                                            **engine_kwargs)
        self.engine.step_delay = 0
        self._fast_sleep_calls: list[float] = []

    def use_fast_sleep(self) -> None:
        async def fast_sleep(seconds: float) -> None:
            self._fast_sleep_calls.append(seconds)
        self.engine._sleep = fast_sleep

    async def start(self) -> None:
        await self.db.initialize()
        await self.db.save_business_connection(CONN_ID, True, True, OWNER_ID)
        statuses = await self.db.list_statuses()
        await self.db.activate_status(statuses[0].key)

    async def deliver(self, message: Any) -> ReplyOutcome:
        return await self.engine.handle_business_message(message)

    async def drain_retries(self) -> None:
        """Await every scheduled rate-limit retry task to completion (deterministic test)."""
        tasks = list(self.engine._rate_limit_retries.values())
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def outcomes(self) -> list[str]:
        async with self.db._read() as conn:
            cursor = await conn.execute("SELECT state FROM reply_deliveries ORDER BY updated_at")
            rows = await cursor.fetchall()
        return [r[0] for r in rows]


# --------------------------------------------------------------------------- #
# Default (flag off): behaviour must be byte-for-byte identical to pre-existing code
# --------------------------------------------------------------------------- #
async def test_auto_retry_is_off_by_default(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    await h.start()
    h.sender.plan = [_retry_after(5)]
    outcome = await h.deliver(make_message(message_id=1))
    assert outcome is ReplyOutcome.FAILED
    assert await h.outcomes() == ["failed"]
    assert len(h.sender.calls) == 1
    # No task was ever scheduled: the opt-in feature only engages when requested.
    assert h.engine._rate_limit_retries == {}
    await h.db.close()


async def test_default_still_needs_a_new_message_to_retry(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    await h.start()
    h.sender.plan = [_retry_after(5)]
    assert await h.deliver(make_message(message_id=1)) is ReplyOutcome.FAILED
    assert await h.deliver(make_message(message_id=2)) is ReplyOutcome.SENT
    assert len(h.sender.calls) == 2
    await h.db.close()


# --------------------------------------------------------------------------- #
# Opt-in: bounded automatic retry
# --------------------------------------------------------------------------- #
async def test_auto_retry_enabled_recovers_without_a_new_customer_message(tmp_path: Path) -> None:
    h = Harness(tmp_path, auto_retry_rate_limit=True, max_retry_after_seconds=30)
    h.use_fast_sleep()
    await h.start()
    h.sender.plan = [_retry_after(5)]  # first attempt: rate-limited; second: succeeds
    outcome = await h.deliver(make_message(message_id=1))
    assert outcome is ReplyOutcome.FAILED  # the synchronous call result is unchanged
    assert await h.outcomes() == ["failed"]
    await h.drain_retries()
    assert len(h.sender.calls) == 2, "the scheduled retry must have attempted a second send"
    assert await h.outcomes() == ["sent"]
    assert h._fast_sleep_calls == [5]
    # No customer message was needed for message_id=2: a later real message now sees
    # the session already answered.
    assert await h.deliver(make_message(message_id=2)) is ReplyOutcome.ALREADY_REPLIED
    await h.db.close()


async def test_auto_retry_never_stacks_more_than_one_task_per_reservation(tmp_path: Path) -> None:
    """A still-pending retry for the same (connection, chat, session) must never be replaced
    or duplicated -- tested directly against the scheduler, with a slow sleep so the first
    task is still pending when the second scheduling attempt is made."""
    h = Harness(tmp_path, auto_retry_rate_limit=True, max_retry_after_seconds=30)
    await h.start()

    async def slow_sleep(_seconds: float) -> None:
        await asyncio.sleep(0.05)
    h.engine._sleep = slow_sleep

    state = await h.db.get_app_state()
    status = await h.db.get_status(state.active_status_key)
    owner = await h.db.get_owner_settings()
    message = make_message(message_id=1)
    kwargs = dict(connection_id=CONN_ID, chat_id=CONTACT_ID, session_id=state.session_id,
                 status=status, message=message, owner=owner, retry_after=1, retry_count=0)

    h.engine._maybe_schedule_rate_limit_retry(**kwargs)
    assert len(h.engine._rate_limit_retries) == 1
    first_task = next(iter(h.engine._rate_limit_retries.values()))

    h.engine._maybe_schedule_rate_limit_retry(**kwargs)
    assert len(h.engine._rate_limit_retries) == 1
    assert next(iter(h.engine._rate_limit_retries.values())) is first_task, (
        "a still-pending retry must never be replaced or duplicated")

    first_task.cancel()
    await asyncio.gather(first_task, return_exceptions=True)
    await h.db.close()


async def test_auto_retry_gives_up_after_one_more_rate_limit(tmp_path: Path) -> None:
    """MAX_AUTO_RATE_LIMIT_RETRIES bounds automatic recovery to one extra attempt."""
    h = Harness(tmp_path, auto_retry_rate_limit=True, max_retry_after_seconds=30)
    h.use_fast_sleep()
    await h.start()
    h.sender.plan = [_retry_after(5), _retry_after(5)]
    await h.deliver(make_message(message_id=1))
    await h.drain_retries()
    assert len(h.sender.calls) == 2, "exactly one automatic retry, then it must stop"
    assert await h.outcomes() == ["failed"]
    assert h.engine._rate_limit_retries == {}
    # The row is still retryable: a later real message may claim it, same as today.
    assert await h.deliver(make_message(message_id=2)) is ReplyOutcome.SENT
    await h.db.close()


async def test_auto_retry_respects_the_configured_bound(tmp_path: Path) -> None:
    h = Harness(tmp_path, auto_retry_rate_limit=True, max_retry_after_seconds=5)
    h.use_fast_sleep()
    await h.start()
    h.sender.plan = [_retry_after(30)]  # exceeds max_retry_after_seconds=5
    outcome = await h.deliver(make_message(message_id=1))
    assert outcome is ReplyOutcome.FAILED
    assert h.engine._rate_limit_retries == {}, "a retry_after above the bound must not be scheduled"
    assert len(h.sender.calls) == 1
    await h.db.close()


async def test_auto_retry_never_fires_after_a_successful_partial_send(tmp_path: Path) -> None:
    """A rate limit after at least one part was delivered is PARTIAL, never auto-retried
    (resending could duplicate the part(s) already received)."""
    h = Harness(tmp_path, auto_retry_rate_limit=True, max_retry_after_seconds=30)
    h.use_fast_sleep()
    await h.start()
    await h.db.replace_reply_steps((await h.db.get_app_state()).active_status_key,
                                   [("text", "یک"), ("text", "دو")])
    h.sender.plan = [None, _retry_after(5)]
    outcome = await h.deliver(make_message(message_id=1))
    assert outcome is ReplyOutcome.PARTIAL
    assert h.engine._rate_limit_retries == {}
    await h.db.close()


async def test_graceful_shutdown_cancels_a_pending_retry(tmp_path: Path) -> None:
    """aclose() must leave no orphaned task and no stray database access after the engine
    (and therefore the database connection it uses) is torn down."""
    h = Harness(tmp_path, auto_retry_rate_limit=True, max_retry_after_seconds=30)
    await h.start()  # real (slow) sleep: the retry must still be pending when we shut down
    h.sender.plan = [_retry_after(5)]
    await h.deliver(make_message(message_id=1))
    assert len(h.engine._rate_limit_retries) == 1
    pending = next(iter(h.engine._rate_limit_retries.values()))
    await h.engine.aclose()
    assert pending.cancelled() or pending.done()
    assert h.engine._rate_limit_retries == {}
    assert len(h.sender.calls) == 1, "the cancelled retry must never have attempted a second send"
    await h.db.close()
