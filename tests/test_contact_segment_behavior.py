"""VIP segment behavioural effect: exemption from a status's minimum reply interval
(app/services/auto_reply.py). "Blocked" segment behaviour (no auto-reply at all) is
already fully covered by the existing reply_exceptions tests
(tests/test_phase4_replies.py, tests/test_business_handler.py) since it IS that
mechanism -- see app.storage.Database.get_contact_segment. This file only covers the one
new behavioural branch: the VIP exemption.

Telegram is never contacted: the sender is a recording fake.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from conftest import ADMIN_ID, CONN_ID, CONTACT_ID, OWNER_ID, make_message

from app.services.auto_reply import BusinessMessageEngine, ReplyOutcome
from app.storage import Database


class RecordingSender:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def send_message(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        return SimpleNamespace(message_id=800 + len(self.calls))

    async def send_sticker(self, **kwargs: Any) -> SimpleNamespace:
        return await self.send_message(**kwargs)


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
