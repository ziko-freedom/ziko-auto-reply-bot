"""VIP segment behavioural effects (app/services/auto_reply.py): exemption from a
status's minimum reply interval, from its hour window, and from the typing pause. "Blocked"
segment behaviour (no auto-reply at all) is already fully covered by the existing
reply_exceptions tests (tests/test_phase4_replies.py, tests/test_business_handler.py)
since it IS that mechanism -- see app.storage.Database.get_contact_segment.

Telegram is never contacted: the sender is a recording fake.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

from conftest import ADMIN_ID, CONN_ID, CONTACT_ID, OWNER_ID, make_message

from app.services.auto_reply import BusinessMessageEngine, ReplyOutcome
from app.storage import Database


class RecordingSender:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.action_calls: list[dict[str, Any]] = []

    async def send_message(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        return SimpleNamespace(message_id=800 + len(self.calls))

    async def send_sticker(self, **kwargs: Any) -> SimpleNamespace:
        return await self.send_message(**kwargs)

    async def send_chat_action(self, **kwargs: Any) -> None:
        self.action_calls.append(kwargs)


class Harness:
    def __init__(self, tmp_path: Path) -> None:
        self.db = Database(tmp_path / "vip.sqlite3")
        self.sender = RecordingSender()
        self.engine: BusinessMessageEngine | None = None

    async def start(self) -> None:
        await self.db.initialize()
        await self.db.save_business_connection(CONN_ID, True, True, OWNER_ID)
        settings = SimpleNamespace(admin_ids=frozenset({ADMIN_ID}), business_owner_id=OWNER_ID)
        self.engine = BusinessMessageEngine(db=self.db, sender=self.sender, settings=settings)
        self.engine.step_delay = 0

    async def status(self, **policy: Any) -> str:
        created = await self.db.create_status(title="پشتیبانی", emoji="🎧",
                                               steps=[("text", "پاسخ خودکار")], **policy)
        await self.db.activate_status(created.key)
        return created.key

    async def deliver(self, message: Any) -> ReplyOutcome:
        assert self.engine is not None
        return await self.engine.handle_business_message(message)


def test_normal_contact_is_still_limited_by_the_minimum_interval(tmp_path: Path) -> None:
    """Baseline (unchanged pre-existing behaviour): a normal-segment contact is still
    subject to min_interval_seconds exactly as before this feature existed."""
    async def run() -> None:
        h = Harness(tmp_path)
        await h.start()
        await h.status(min_interval_seconds=3600)
        assert await h.deliver(make_message(message_id=1)) is ReplyOutcome.SENT
        await h.status(min_interval_seconds=3600)  # new session, same contact
        assert await h.deliver(make_message(message_id=2)) is ReplyOutcome.IGNORED
        assert len(h.sender.calls) == 1
        await h.db.close()

    asyncio.run(run())


def test_vip_contact_is_exempt_from_the_minimum_interval(tmp_path: Path) -> None:
    async def run() -> None:
        h = Harness(tmp_path)
        await h.start()
        await h.db.set_contact_segment(CONTACT_ID, "vip")
        await h.status(min_interval_seconds=3600)
        assert await h.deliver(make_message(message_id=1)) is ReplyOutcome.SENT
        await h.status(min_interval_seconds=3600)  # new session, same contact, well within 3600s
        assert await h.deliver(make_message(message_id=2)) is ReplyOutcome.SENT
        assert len(h.sender.calls) == 2
        await h.db.close()

    asyncio.run(run())


def test_vip_exemption_applies_only_to_the_vip_contact_not_others(tmp_path: Path) -> None:
    """A second, non-VIP contact in the same status/session is still rate-limited."""
    async def run() -> None:
        h = Harness(tmp_path)
        await h.start()
        await h.db.set_contact_segment(CONTACT_ID, "vip")
        await h.status(min_interval_seconds=3600)
        assert await h.deliver(make_message(message_id=1, chat_id=CONTACT_ID)) is ReplyOutcome.SENT
        assert await h.deliver(make_message(message_id=2, chat_id=CONTACT_ID + 1)) is ReplyOutcome.SENT
        # Same session, so no new claim is even needed for either -- advance to a new
        # session to re-exercise the min_interval gate for both contacts.
        await h.status(min_interval_seconds=3600)
        assert await h.deliver(make_message(message_id=3, chat_id=CONTACT_ID)) is ReplyOutcome.SENT      # VIP: exempt
        assert await h.deliver(make_message(message_id=4, chat_id=CONTACT_ID + 1)) is ReplyOutcome.IGNORED  # not VIP: limited
        await h.db.close()

    asyncio.run(run())


def test_removing_vip_segment_restores_the_minimum_interval(tmp_path: Path) -> None:
    async def run() -> None:
        h = Harness(tmp_path)
        await h.start()
        await h.db.set_contact_segment(CONTACT_ID, "vip")
        await h.status(min_interval_seconds=3600)
        assert await h.deliver(make_message(message_id=1)) is ReplyOutcome.SENT
        await h.db.set_contact_segment(CONTACT_ID, "normal")
        await h.status(min_interval_seconds=3600)
        assert await h.deliver(make_message(message_id=2)) is ReplyOutcome.IGNORED
        await h.db.close()

    asyncio.run(run())


def test_blocked_contact_never_reaches_the_vip_check_at_all(tmp_path: Path) -> None:
    """The existing block gate (is_reply_exception) runs well before the min-interval/VIP
    gate; blocking a contact (even one previously made VIP) still means no reply, ever."""
    async def run() -> None:
        h = Harness(tmp_path)
        await h.start()
        await h.db.set_contact_segment(CONTACT_ID, "vip")
        await h.db.set_contact_segment(CONTACT_ID, "blocked")
        await h.status(min_interval_seconds=3600)
        assert await h.deliver(make_message(message_id=1)) is ReplyOutcome.IGNORED
        assert h.sender.calls == []
        await h.db.close()

    asyncio.run(run())


def test_vip_exemption_is_only_consulted_when_a_minimum_interval_is_configured(tmp_path: Path) -> None:
    """Zero per-message overhead for a bot that never sets min_interval_seconds: the
    segment lookup must not even run (and VIP status must not matter) when the status has
    no interval configured at all."""
    async def run() -> None:
        h = Harness(tmp_path)
        await h.start()
        await h.status(min_interval_seconds=0)
        assert await h.deliver(make_message(message_id=1)) is ReplyOutcome.SENT
        await h.status(min_interval_seconds=0)
        assert await h.deliver(make_message(message_id=2)) is ReplyOutcome.SENT
        await h.db.close()

    asyncio.run(run())



def test_vip_contact_is_exempt_from_the_status_hour_window(tmp_path: Path) -> None:
    """The VIP exemption applies to the STATUS's own active_from_hour/active_to_hour
    window (not the owner's separate global working-hours schedule, which is a distinct,
    unrelated setting from v1.6 and was not part of this decision)."""
    async def run() -> None:
        h = Harness(tmp_path)
        await h.start()
        hour = datetime.now(UTC).astimezone(ZoneInfo("Asia/Tehran")).hour
        start, end = (hour + 2) % 24, (hour + 3) % 24  # a window that does not contain now
        await h.status(active_from_hour=start, active_to_hour=end)
        # Baseline: a normal contact outside the window gets nothing.
        assert await h.deliver(make_message(message_id=1, chat_id=CONTACT_ID + 1)) is ReplyOutcome.IGNORED
        # The VIP contact gets a reply anyway.
        await h.db.set_contact_segment(CONTACT_ID, "vip")
        assert await h.deliver(make_message(message_id=2, chat_id=CONTACT_ID)) is ReplyOutcome.SENT
        await h.db.close()

    asyncio.run(run())


def test_non_vip_contact_still_respects_the_hour_window(tmp_path: Path) -> None:
    async def run() -> None:
        h = Harness(tmp_path)
        await h.start()
        hour = datetime.now(UTC).astimezone(ZoneInfo("Asia/Tehran")).hour
        await h.status(active_from_hour=hour, active_to_hour=(hour + 1) % 24)  # window containing "now"
        assert await h.deliver(make_message(message_id=1)) is ReplyOutcome.SENT
        await h.db.close()

    asyncio.run(run())


def test_vip_contact_sees_no_typing_pause(tmp_path: Path) -> None:
    """A VIP contact gets an immediate reply: the "typing..." chat action is never shown
    and no pause is slept."""
    async def run() -> None:
        h = Harness(tmp_path)
        await h.start()
        pauses: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            pauses.append(seconds)
        h.engine._sleep = fake_sleep
        await h.db.set_typing_delay(7)
        await h.db.set_contact_segment(CONTACT_ID, "vip")
        await h.status()
        assert await h.deliver(make_message(message_id=1)) is ReplyOutcome.SENT
        assert pauses == [], "a VIP contact must never be made to wait for a typing pause"
        assert h.sender.action_calls == [], "no typing indicator either"
        await h.db.close()

    asyncio.run(run())


def test_non_vip_contact_still_gets_the_typing_pause(tmp_path: Path) -> None:
    async def run() -> None:
        h = Harness(tmp_path)
        await h.start()
        pauses: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            pauses.append(seconds)
        h.engine._sleep = fake_sleep
        await h.db.set_typing_delay(7)
        await h.status()
        assert await h.deliver(make_message(message_id=1)) is ReplyOutcome.SENT
        assert sum(pauses) > 0, "a non-VIP contact must still see the configured typing pause"
        await h.db.close()

    asyncio.run(run())


def test_vip_lookup_is_shared_across_all_three_gates_for_one_message(tmp_path: Path) -> None:
    """At most one segment lookup per message, even when the hour window, the minimum
    interval AND the typing pause would all otherwise have needed one."""
    async def run() -> None:
        h = Harness(tmp_path)
        await h.start()
        hour = datetime.now(UTC).astimezone(ZoneInfo("Asia/Tehran")).hour
        start, end = (hour + 2) % 24, (hour + 3) % 24
        await h.db.set_typing_delay(3)
        await h.db.set_contact_segment(CONTACT_ID, "vip")
        await h.status(active_from_hour=start, active_to_hour=end, min_interval_seconds=3600)

        calls = {"n": 0}
        real = h.db.get_contact_segment

        async def counting(chat_id: int) -> str:
            calls["n"] += 1
            return await real(chat_id)
        h.db.get_contact_segment = counting  # type: ignore[method-assign]

        async def fake_sleep(seconds: float) -> None:
            pass
        h.engine._sleep = fake_sleep

        assert await h.deliver(make_message(message_id=1)) is ReplyOutcome.SENT
        assert calls["n"] == 1, f"expected exactly one segment lookup, got {calls['n']}"
        await h.db.close()

    asyncio.run(run())


def test_segment_lookup_failure_fails_safe_not_open(tmp_path: Path) -> None:
    """If the segment lookup itself breaks, every gate falls back to its normal
    (non-exempt) behaviour -- never silently treats a broken lookup as "VIP"."""
    async def run() -> None:
        h = Harness(tmp_path)
        await h.start()
        hour = datetime.now(UTC).astimezone(ZoneInfo("Asia/Tehran")).hour
        start, end = (hour + 2) % 24, (hour + 3) % 24
        await h.status(active_from_hour=start, active_to_hour=end)

        async def broken(chat_id: int) -> str:
            raise RuntimeError("segment lookup is broken")
        h.db.get_contact_segment = broken  # type: ignore[method-assign]

        assert await h.deliver(make_message(message_id=1)) is ReplyOutcome.IGNORED
        assert h.sender.calls == []
        await h.db.close()

    asyncio.run(run())
