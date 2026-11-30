"""app/storage.py AI settings/usage methods (additive tables, created on demand).

Mirrors the existing test style in tests/test_storage.py (unittest.IsolatedAsyncioTestCase,
tempfile.TemporaryDirectory + addCleanup) rather than importing across test modules.
"""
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


class AISettingsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "ai-settings.sqlite3"
        self.db = Database(self.path)
        await self.db.initialize()
        self.addAsyncCleanup(self.db.close)

    def raw_query(self, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        with closing(sqlite3.connect(self.path)) as raw:
            return raw.execute(sql, params).fetchall()

    async def test_default_settings_are_disabled_with_no_key(self) -> None:
        settings = await self.db.get_ai_settings()
        self.assertFalse(settings.enabled)
        self.assertIsNone(settings.encrypted_api_key)
        self.assertEqual(settings.provider, "anthropic")
        self.assertEqual(settings.confidence_threshold, 0.6)

    async def test_enable_without_a_key_is_rejected(self) -> None:
        with self.assertRaises(InvalidReplyTextError):
            await self.db.set_ai_enabled(True)

    async def test_set_key_then_enable_succeeds(self) -> None:
        await self.db.set_ai_api_key("opaque-ciphertext-1")
        settings = await self.db.set_ai_enabled(True)
        self.assertTrue(settings.enabled)
        self.assertEqual(settings.encrypted_api_key, "opaque-ciphertext-1")

    async def test_clear_key_also_disables(self) -> None:
        await self.db.set_ai_api_key("opaque-ciphertext-1")
        await self.db.set_ai_enabled(True)
        settings = await self.db.clear_ai_api_key()
        self.assertFalse(settings.enabled)
        self.assertIsNone(settings.encrypted_api_key)

    async def test_set_provider_validates_the_name(self) -> None:
        settings = await self.db.set_ai_provider("openai", model="gpt-4o-mini")
        self.assertEqual(settings.provider, "openai")
        self.assertEqual(settings.model, "gpt-4o-mini")
        with self.assertRaises(InvalidReplyTextError):
            await self.db.set_ai_provider("not-a-real-provider")

    async def test_confidence_threshold_bounds(self) -> None:
        settings = await self.db.set_ai_confidence_threshold(0.85)
        self.assertEqual(settings.confidence_threshold, 0.85)
        with self.assertRaises(InvalidReplyTextError):
            await self.db.set_ai_confidence_threshold(1.5)
        with self.assertRaises(InvalidReplyTextError):
            await self.db.set_ai_confidence_threshold(-0.1)

    async def test_system_prompt_length_limit(self) -> None:
        await self.db.set_ai_system_prompt("be concise and friendly")
        settings = await self.db.get_ai_settings()
        self.assertEqual(settings.system_prompt, "be concise and friendly")
        with self.assertRaises(InvalidReplyTextError):
            await self.db.set_ai_system_prompt("x" * 2001)

    async def test_limits_bounds(self) -> None:
        settings = await self.db.set_ai_limits(max_tokens=500, timeout_seconds=15)
        self.assertEqual(settings.max_tokens, 500)
        self.assertEqual(settings.timeout_seconds, 15)
        with self.assertRaises(InvalidReplyTextError):
            await self.db.set_ai_limits(max_tokens=10, timeout_seconds=15)
        with self.assertRaises(InvalidReplyTextError):
            await self.db.set_ai_limits(max_tokens=500, timeout_seconds=60)

    async def test_usage_accumulates_across_calls(self) -> None:
        await self.db.record_ai_usage(tokens=10, success=True)
        await self.db.record_ai_usage(tokens=5, success=False)
        await self.db.record_ai_usage(tokens=20, success=True)
        usage = await self.db.get_ai_usage()
        self.assertEqual(usage.total_calls, 3)
        self.assertEqual(usage.total_tokens, 35)
        self.assertEqual(usage.total_failures, 1)
        self.assertIsNotNone(usage.last_called_at)

    async def test_default_usage_is_zeroed(self) -> None:
        usage = await self.db.get_ai_usage()
        self.assertEqual(usage.total_calls, 0)
        self.assertEqual(usage.total_tokens, 0)
        self.assertEqual(usage.total_failures, 0)
        self.assertIsNone(usage.last_called_at)

    async def test_tables_are_created_lazily_not_at_initialize(self) -> None:
        """Additive, like reply_behaviour/brand_names: a fresh database has no ai_settings
        or ai_usage table until the AI feature is touched for the first time."""
        def table_exists(name: str) -> bool:
            rows = self.raw_query(
                "SELECT name FROM sqlite_master WHERE type='table' AND name = ?", (name,)
            )
            return bool(rows)

        self.assertFalse(table_exists("ai_settings"))
        self.assertFalse(table_exists("ai_usage"))
        await self.db.get_ai_settings()  # read-with-fallback: must not create the table
        self.assertFalse(table_exists("ai_settings"))
        await self.db.set_ai_api_key("x")  # a write does create it
        self.assertTrue(table_exists("ai_settings"))

    async def test_no_column_can_hold_message_content(self) -> None:
        """Same privacy guard as tests/test_storage.py::test_no_column_can_hold_message_content,
        extended to the new AI tables: ``system_prompt`` is owner-authored configuration,
        never customer message content, and no column stores per-message AI output."""
        await self.db.set_ai_api_key("x")  # creates ai_settings
        await self.db.record_ai_usage(tokens=1, success=True)  # creates ai_usage
        forbidden = {"customer_text", "message_text", "reply_text", "body", "caption"}
        for table in ("ai_settings", "ai_usage"):
            columns = {row[1] for row in self.raw_query(f"PRAGMA table_info({table})")}
            self.assertFalse(columns & forbidden, f"{table} has a content-like column")
