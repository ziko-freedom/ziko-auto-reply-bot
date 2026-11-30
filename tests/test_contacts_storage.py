"""app/storage.py basic-CRM contact methods (additive table, created on demand)."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

aiosqlite = pytest.importorskip("aiosqlite")

from app.storage import Database, InvalidReplyTextError  # noqa: E402

CHAT_ID = 555001


class ContactStorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "contacts.sqlite3"
        self.db = Database(self.path)
        await self.db.initialize()
        self.addAsyncCleanup(self.db.close)

    def raw_query(self, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        with closing(sqlite3.connect(self.path)) as raw:
            return raw.execute(sql, params).fetchall()

    async def test_unknown_contact_returns_none(self) -> None:
        self.assertIsNone(await self.db.get_contact(CHAT_ID))

    async def test_set_label_creates_the_contact(self) -> None:
        contact = await self.db.set_contact_label(CHAT_ID, "VIP")
        self.assertEqual(contact.chat_id, CHAT_ID)
        self.assertEqual(contact.label, "VIP")
        self.assertEqual(contact.note, "")

    async def test_set_note_creates_the_contact(self) -> None:
        contact = await self.db.set_contact_note(CHAT_ID, "Prefers morning replies")
        self.assertEqual(contact.note, "Prefers morning replies")
        self.assertEqual(contact.label, "")

    async def test_label_then_note_preserves_both(self) -> None:
        await self.db.set_contact_label(CHAT_ID, "VIP")
        contact = await self.db.set_contact_note(CHAT_ID, "Called about order #123")
        self.assertEqual(contact.label, "VIP")
        self.assertEqual(contact.note, "Called about order #123")

    async def test_updating_label_does_not_erase_an_existing_note(self) -> None:
        await self.db.set_contact_note(CHAT_ID, "Existing note")
        contact = await self.db.set_contact_label(CHAT_ID, "New label")
        self.assertEqual(contact.label, "New label")
        self.assertEqual(contact.note, "Existing note")

    async def test_label_whitespace_is_collapsed(self) -> None:
        contact = await self.db.set_contact_label(CHAT_ID, "  VIP   Customer  ")
        self.assertEqual(contact.label, "VIP Customer")

    async def test_label_length_limit(self) -> None:
        await self.db.set_contact_label(CHAT_ID, "x" * 32)
        with self.assertRaises(InvalidReplyTextError):
            await self.db.set_contact_label(CHAT_ID, "x" * 33)

    async def test_note_length_limit(self) -> None:
        await self.db.set_contact_note(CHAT_ID, "x" * 500)
        with self.assertRaises(InvalidReplyTextError):
            await self.db.set_contact_note(CHAT_ID, "x" * 501)

    async def test_list_contacts_orders_by_most_recently_updated(self) -> None:
        await self.db.set_contact_label(1, "first")
        await self.db.set_contact_label(2, "second")
        await self.db.set_contact_label(3, "third")
        contacts = await self.db.list_contacts()
        self.assertEqual([c.chat_id for c in contacts], [3, 2, 1])

    async def test_delete_contact(self) -> None:
        await self.db.set_contact_label(CHAT_ID, "VIP")
        self.assertTrue(await self.db.delete_contact(CHAT_ID))
        self.assertIsNone(await self.db.get_contact(CHAT_ID))

    async def test_delete_unknown_contact_returns_false(self) -> None:
        self.assertFalse(await self.db.delete_contact(CHAT_ID))

    async def test_table_is_created_lazily_not_at_initialize(self) -> None:
        """Additive, like ai_settings/reply_behaviour: a fresh database has no contacts
        table until the CRM feature is touched for the first time."""
        def table_exists() -> bool:
            rows = self.raw_query(
                "SELECT name FROM sqlite_master WHERE type='table' AND name = 'contacts'"
            )
            return bool(rows)

        self.assertFalse(table_exists())
        await self.db.get_contact(CHAT_ID)  # read-with-fallback: must not create the table
        self.assertFalse(table_exists())
        await self.db.set_contact_label(CHAT_ID, "x")  # a write does create it
        self.assertTrue(table_exists())

    async def test_no_column_can_hold_message_content(self) -> None:
        """Same privacy guard as tests/test_storage.py's own test of the same name,
        extended to the contacts table: label/note are owner-authored metadata about a
        contact, never the contact's own message content."""
        await self.db.set_contact_label(CHAT_ID, "x")
        forbidden = {"customer_text", "message_text", "reply_text", "body", "caption"}
        columns = {row[1] for row in self.raw_query("PRAGMA table_info(contacts)")}
        self.assertFalse(columns & forbidden, "contacts has a content-like column")



class ContactSegmentTests(unittest.IsolatedAsyncioTestCase):
    """Segment (normal/vip/blocked) unification: "blocked" is the existing
    reply_exceptions mechanism, not a second table -- see
    app.storage.Database.get_contact_segment/set_contact_segment."""

    async def asyncSetUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "segments.sqlite3"
        self.db = Database(self.path)
        await self.db.initialize()
        self.addAsyncCleanup(self.db.close)

    async def test_default_segment_is_normal(self) -> None:
        self.assertEqual(await self.db.get_contact_segment(CHAT_ID), "normal")

    async def test_set_vip_then_blocked_then_normal(self) -> None:
        await self.db.set_contact_segment(CHAT_ID, "vip")
        self.assertEqual(await self.db.get_contact_segment(CHAT_ID), "vip")
        await self.db.set_contact_segment(CHAT_ID, "blocked")
        self.assertEqual(await self.db.get_contact_segment(CHAT_ID), "blocked")
        await self.db.set_contact_segment(CHAT_ID, "normal")
        self.assertEqual(await self.db.get_contact_segment(CHAT_ID), "normal")

    async def test_invalid_segment_is_rejected(self) -> None:
        with self.assertRaises(InvalidReplyTextError):
            await self.db.set_contact_segment(CHAT_ID, "super-vip")

    async def test_blocked_is_the_existing_reply_exceptions_mechanism(self) -> None:
        """No second table: setting 'blocked' must show up in list_reply_exceptions, and
        the legacy add_reply_exception API must be reflected in get_contact_segment."""
        await self.db.set_contact_segment(CHAT_ID, "blocked")
        self.assertIn(CHAT_ID, await self.db.list_reply_exceptions())
        self.assertTrue(await self.db.is_reply_exception(CHAT_ID))

        await self.db.set_contact_segment(CHAT_ID, "normal")
        self.assertNotIn(CHAT_ID, await self.db.list_reply_exceptions())

    async def test_legacy_block_unblock_cycle_never_resurrects_a_stale_vip_flag(self) -> None:
        """The regression this feature specifically guards against: a contact made VIP
        through the new segment control, then blocked and unblocked through the OLDER
        '🚫 استثناهای پاسخ' panel (add_reply_exception/remove_reply_exception directly,
        bypassing set_contact_segment entirely) must come back as 'normal', never as a
        silently-resurrected 'vip'."""
        await self.db.set_contact_segment(CHAT_ID, "vip")
        self.assertEqual(await self.db.get_contact_segment(CHAT_ID), "vip")

        await self.db.add_reply_exception(CHAT_ID)  # the OLDER panel's own call
        self.assertEqual(await self.db.get_contact_segment(CHAT_ID), "blocked")

        await self.db.remove_reply_exception(CHAT_ID)  # the OLDER panel's own call
        self.assertEqual(await self.db.get_contact_segment(CHAT_ID), "normal")

    async def test_blocking_a_contact_with_no_contacts_row_creates_none(self) -> None:
        """Blocking purely through the legacy mechanism (a chat ID never added to the
        CRM contact list) must never fabricate a ROW in the contacts table just to track
        that -- get_contact still reports the contact (synthesized, segment='blocked',
        empty label/note), it just has no row of its own. This was asserted the OPPOSITE
        way in an earlier version of this test (assertIsNone on get_contact itself),
        which directly contradicted test_get_contact_reports_segment_for_a_blocked_contact
        _with_no_row below and the actual (correct) design verified against a real server
        run; fixed to assert what the title says: no ROW, not no ContactInfo."""
        await self.db.add_reply_exception(CHAT_ID)
        self.assertEqual(await self.db.get_contact_segment(CHAT_ID), "blocked")
        contact = await self.db.get_contact(CHAT_ID)
        self.assertIsNotNone(contact)
        self.assertEqual(contact.segment, "blocked")
        self.assertEqual(contact.label, "")
        async with self.db._read() as conn:
            row = await conn.execute("SELECT 1 FROM contacts WHERE chat_id = ?", (CHAT_ID,))
            self.assertIsNone(await row.fetchone())

    async def test_get_contact_reports_segment_for_a_blocked_contact_with_no_row(self) -> None:
        """list_contacts/get_contact must surface a legacy-blocked contact even though it
        has no label/note row of its own."""
        await self.db.add_reply_exception(CHAT_ID)
        contact = await self.db.get_contact(CHAT_ID)
        self.assertIsNotNone(contact)
        self.assertEqual(contact.segment, "blocked")
        contacts = await self.db.list_contacts()
        self.assertIn(CHAT_ID, [c.chat_id for c in contacts])

    async def test_set_label_does_not_change_segment(self) -> None:
        await self.db.set_contact_segment(CHAT_ID, "vip")
        await self.db.set_contact_label(CHAT_ID, "Loyal customer")
        self.assertEqual(await self.db.get_contact_segment(CHAT_ID), "vip")
        contact = await self.db.get_contact(CHAT_ID)
        self.assertEqual(contact.label, "Loyal customer")
        self.assertEqual(contact.segment, "vip")

    async def test_contacts_table_upgrades_in_place_when_segment_column_is_missing(self) -> None:
        """Simulates a v1.8.0 database (contacts table without the segment column) being
        opened by this version: the column must be added automatically, in place, with no
        data loss, the first time any contacts method runs."""
        async with self.db._write() as conn:
            await conn.execute("DROP TABLE IF EXISTS contacts")
            await conn.execute(
                "CREATE TABLE contacts (chat_id INTEGER PRIMARY KEY, label TEXT NOT NULL "
                "DEFAULT '', note TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL) WITHOUT ROWID"
            )
            await conn.execute(
                "INSERT INTO contacts (chat_id, label, note, updated_at) VALUES (?, ?, ?, ?)",
                (CHAT_ID, "Pre-existing label", "Pre-existing note", "2026-01-01T00:00:00.000000Z"),
            )
        contact = await self.db.get_contact(CHAT_ID)
        self.assertIsNotNone(contact)
        self.assertEqual(contact.label, "Pre-existing label")
        self.assertEqual(contact.note, "Pre-existing note")
        self.assertEqual(contact.segment, "normal")  # new column's default, data preserved
