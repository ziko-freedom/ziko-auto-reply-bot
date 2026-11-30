"""Shared data contracts for ZIKO Personal Assistant.

These immutable dataclasses are the only types exchanged between the storage
layer and the other modules (admin interface, business-message handlers).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class DeliveryOutcome(Enum):
    """How an auto-reply send attempt ended, from the sender's point of view.

    SENT:       Telegram confirmed delivery (sendMessage returned a Message).
    REJECTED:   Telegram returned an API error response (ok=false, e.g. 400/403/429),
                so the message was definitely NOT delivered. A later incoming message
                may retry.
    UNCERTAIN:  The outcome is unknown (timeout, connection reset after the request was
                sent, HTTP 5xx, process shutdown mid-send ...). The message MAY have been
                delivered, so it is never retried automatically (at-most-once priority).
    """

    SENT = "sent"
    REJECTED = "rejected"
    UNCERTAIN = "uncertain"
    PARTIAL = "partial"  # some parts were delivered, then a part failed; never retried


@dataclass(frozen=True, slots=True)
class AppState:
    """Global auto-reply state (a single row in the database)."""

    enabled: bool
    active_status_key: str | None
    session_id: str | None
    updated_at: str


@dataclass(frozen=True, slots=True)
class Status:
    """A selectable status. ``reply_text`` mirrors its first text step (kept for compatibility)."""

    key: str
    title: str
    emoji: str
    reply_text: str
    is_active: bool = True
    reply_mode: str = "reply"  # "plain" or "reply" (quotes the incoming message)
    min_interval_seconds: int = 0
    active_from_hour: int | None = None  # local hour window in the owner's timezone
    active_to_hour: int | None = None


@dataclass(frozen=True, slots=True)
class ReplyStep:
    """One message of a status reply: text, emoji or sticker (content = file_id)."""

    position: int
    kind: str
    content: str


@dataclass(frozen=True, slots=True)
class OwnerSettings:
    """Owner preferences used to personalise replies. The contact's name is never stored."""

    timezone: str
    language: str
    owner_name: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class BusinessConnectionState:
    """The state of a Telegram Business connection as last reported by Telegram."""

    connection_id: str
    is_enabled: bool
    can_reply: bool
    owner_user_id: int


@dataclass(frozen=True, slots=True)
class AISettings:
    """Optional AI reply engine configuration (one row per bot). Off by default.

    ``encrypted_api_key`` is opaque ciphertext (see app/ai_key.py) -- the storage layer
    never sees or needs the plaintext key. ``confidence_threshold`` gates a HEURISTIC
    confidence score (see app/ai/providers.py); it is not a provider-reported probability.
    """

    enabled: bool = False
    provider: str = "anthropic"  # "anthropic" | "openai" | "gemini"
    model: str = ""
    encrypted_api_key: str | None = None
    confidence_threshold: float = 0.6
    system_prompt: str = ""
    max_tokens: int = 300
    timeout_seconds: int = 8


@dataclass(frozen=True, slots=True)
class AIUsage:
    """Aggregate AI usage counters. Never includes message content or per-message detail."""

    total_calls: int = 0
    total_tokens: int = 0
    total_failures: int = 0
    last_called_at: str | None = None


@dataclass(frozen=True, slots=True)
class ContactInfo:
    """Owner-authored notes about one contact (basic CRM). ``chat_id`` is the only field
    ever derived from Telegram; ``label`` and ``note`` are written by the business owner
    through the admin panel and are NEVER populated from the contact's own messages --
    see app/handlers/contacts_panel.py and SECURITY.md section 3b.

    ``segment`` (v1.9): "normal" (default) | "vip" | "blocked". "blocked" is read from the
    existing reply_exceptions mechanism (single source of truth, no second blocking table
    -- see app.storage.Database.get_contact_segment); "vip" exempts the contact from a
    status's minimum reply interval (app/services/auto_reply.py).
    """

    chat_id: int
    label: str = ""
    note: str = ""
    updated_at: str = ""
    segment: str = "normal"


# Initial statuses seeded on first start. Existing rows (and any text the owner
# has edited since) are never overwritten by seeding.
DEFAULT_STATUSES: tuple[Status, ...] = (
    Status(
        key="sleeping",
        title="در حال خواب",
        emoji="😴",
        reply_text="سلام! الان خوابم و نمی‌تونم جواب بدم. وقتی بیدار شدم حتماً بهت پیام می‌دم. 😴",
    ),
    Status(
        key="cooking",
        title="در حال آشپزی",
        emoji="🍳",
        reply_text="سلام! الان مشغول آشپزی‌ام و دستم بنده. بعد از اینکه کارم تموم شد جواب می‌دم. 🍳",
    ),
    Status(
        key="gaming",
        title="در حال بازی",
        emoji="🎮",
        reply_text="سلام! الان وسط بازی‌ام و نمی‌تونم جواب بدم. به محض اینکه بازی تموم شد بهت پیام می‌دم. 🎮",
    ),
    Status(
        key="away",
        title="بیرون از خانه",
        emoji="🚶",
        reply_text="سلام! الان بیرون از خونه‌ام و دسترسی‌م محدوده. وقتی برگشتم جواب می‌دم. 🚶",
    ),
    Status(
        key="studying",
        title="در حال مطالعه",
        emoji="📚",
        reply_text="سلام! الان مشغول مطالعه‌ام و تمرکز دارم. بعد از اینکه تموم کردم بهت پیام می‌دم. 📚",
    ),
    Status(
        key="working",
        title="مشغول کار",
        emoji="🛠",
        reply_text="سلام! الان سرم شلوغه و مشغول کارم. به محض اینکه وقتم آزاد شد جواب می‌دم. 🛠",
    ),
)
