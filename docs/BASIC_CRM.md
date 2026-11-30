# Basic CRM: contact notes and labels (v1.8.0)

Owner panel → **🧰 امکانات پیشرفته** → **👥 یادداشت مخاطبین**.

A simple per-bot address book of short, owner-written notes about individual contacts,
keyed by their numeric Telegram chat ID — the same ID an owner already needs for
**🚫 استثناهای پاسخ**.

## What this is, and is not

- **Is**: a place for the business owner to jot down a short label and a free-text note
  (e.g. "تماس گرفت درباره سفارش #123") about a contact, purely for their own reference
  inside the admin panel — plus (v1.9) one explicit, tri-state **segment**: normal, VIP,
  or blocked.
- **Is not**: a feature that reads, summarizes, or extracts anything from the contact's own
  messages. Every value is typed in or chosen by the owner. See `SECURITY.md` section 3b.
- **Label and note have no behavioural effect.** They are never read by the business
  message engine (`app/services/auto_reply.py`).
- **Segment has exactly three, deliberate behavioural effects** (v1.9), all for **VIP**:
  exempt from a status's minimum reply interval (`min_interval_seconds`); exempt from a
  status's own hour window (`active_from_hour`/`active_to_hour`); and no typing pause
  (an immediate reply, with no "در حال نوشتن…" indicator, even when the owner configured
  one). **Blocked** is not a new mechanism: it IS the existing "🚫 استثناهای پاسخ" gate (no
  second blocking table; see "Segments" below). **Normal** (default) changes nothing from
  pre-segment behaviour.

## Fields

| Field | Limit | Notes |
|---|---|---|
| چت آیدی (chat_id) | — | numeric Telegram chat ID, entered by the owner |
| برچسب (label) | 32 characters | short tag; whitespace is collapsed |
| یادداشت (note) | 500 characters | free text |

## Storage

Additive table `contacts` (`app/storage.py`), created on demand like `ai_settings` /
`reply_behaviour`: no schema-version bump, so a rollback to an earlier release simply never
reads it and loses nothing it did not already not-have. Setting only the label, or only the
note, never erases the other field (`tests/test_contacts_storage.py::
test_updating_label_does_not_erase_an_existing_note`).

### Segments (v1.9)

| Segment | Behavioural effect | Where it is stored |
|---|---|---|
| عادی (normal) | None -- default, unchanged pre-segment behaviour | `contacts.segment = 'normal'` |
| VIP | Exempt from a status's minimum reply interval (`min_interval_seconds`); exempt from a status's own hour window (`active_from_hour`/`active_to_hour`); no typing pause (instant reply, no "در حال نوشتن…") | `contacts.segment = 'vip'` |
| مسدود (blocked) | No auto-reply at all | the **pre-existing** `reply_exceptions` table -- NOT a new table |

The segment lookup (`get_contact_segment`) is lazy and cached once per message: it only
runs the first time one of the three gates above would otherwise have refused or delayed
the reply, and never more than once even when more than one gate needs it. A bot that
never configures an hour window, a minimum interval, or a typing pause -- or whose
contact never actually hits any of them -- pays zero extra database queries per message.
If the lookup itself fails for any reason, every gate falls back to its normal (fully
enforced) behaviour; a broken lookup can never be mistaken for "VIP".

Note: the exempted hour window is the **status's own** `active_from_hour`/
`active_to_hour` (per-status, set in "🧩 مدیریت وضعیتها" → a status → "⚙️ سیاست پاسخ").
It is a separate, unrelated setting from the owner's global working-hours schedule
("⏰ زمانبندی و تایپ", v1.6) -- VIP does **not** exempt a contact from the owner's global
schedule.

Setting "blocked" is a thin wrapper over the already-shipped `add_reply_exception`
(the same mechanism the older "🚫 استثناهای پاسخ" panel uses); the `contacts.segment`
column is reset to `'normal'` at the same time, and `add_reply_exception` itself does the
same reset regardless of which panel called it. This means blocking or unblocking a
contact through EITHER panel always leaves a single, consistent segment -- a contact can
never end up both blocked and silently still-VIP underneath. The `contacts` table's
`segment` column is upgraded in place (`ALTER TABLE ... ADD COLUMN`) the first time any
contacts method runs on a database created before this column existed (v1.8.0); existing
labels and notes are preserved.

## Panel flow

1. **👥 یادداشت مخاطبین** → list of known contacts (label, segment badge, chat ID) →
   **➕ افزودن مخاطب**.
2. Send the contact's numeric chat ID. Re-sending an ID already in the list opens its
   existing entry instead of wiping it.
3. From a contact's view: tap **عادی / ⭐ VIP / 🚫 مسدود** to set the segment; **✏️ برچسب**
   or **📝 یادداشت** to edit either field (text input); **🗑 حذف مخاطب** to remove the
   entry entirely (does not unblock a blocked contact -- segment lives independently of
   the row, see Storage above).

## Verification status

Genuinely executed in this environment:
- The pure validation logic (label whitespace collapsing, the 32/500-character limits).
- The segment unification logic itself, reimplemented with plain stdlib `sqlite3` (this
  sandbox has no `aiosqlite`) and run against the real scenarios: normal→VIP→blocked→
  normal transitions through the new panel; the specific regression this feature guards
  against (VIP contact blocked and later unblocked through the OLDER "🚫 استثناهای پاسخ"
  panel directly, bypassing `set_contact_segment` entirely -- confirmed they come back as
  "normal", never a stale resurrected "vip"); blocking a contact with no `contacts` row at
  all (confirmed no row is fabricated just to track that); and the `get_contact`/
  `list_contacts` merge logic that synthesizes a `ContactInfo` for a legacy-blocked
  contact that has no label/note row.

Written and syntax-checked (125+ project `.py` files all compile with zero errors) but
NOT executed end to end in this sandbox (no `aiosqlite`/`aiogram` installed here):
`tests/test_contacts_storage.py`, `tests/test_contacts_panel.py`,
`tests/test_contact_segment_behavior.py`. Run them before relying on this feature:

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q -ra tests/test_contacts_storage.py tests/test_contacts_panel.py \
                        tests/test_contact_segment_behavior.py
python -m pytest -q -ra      # full suite -- confirm zero new failures/errors
```
