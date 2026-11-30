# IMPLEMENTATION_REPORT.md — Contact Segments: VIP / Normal / Blocked (v1.9.0)

## Scope
Follow-up to the basic CRM feature (v1.8.0), per the user's explicit decisions:
1. "Blocked" unifies with the existing `reply_exceptions` mechanism -- no second,
   parallel blocking table.
2. "VIP" exempts a contact from a status's minimum reply interval.

## Why not a literal rip-and-replace of reply_exceptions
`reply_exceptions` is part of the CORE versioned schema (`database_schema.sql`,
`SCHEMA_VERSION=3`), not an additive table like `contacts`. It is read by
`platform_overview.py`, `dbdiag.py`, the existing "🚫 استثناهای پاسخ" admin panel, and
covered by passing tests (`tests/test_phase4_replies.py`). Deleting or renaming it would
be a destructive, high-blast-radius change to already-shipped, tested functionality --
directly against the master brief's own rule ("never destroy existing customer data",
"never silently break backward compatibility").

**Engineering interpretation delivered instead:** true unification at the level that
matters -- ONE API (`get_contact_segment` / `set_contact_segment`), ONE always-consistent
state per contact (never both "blocked" and secretly-still-"vip" underneath), by making
"blocked" a thin, fully-delegating wrapper OVER the existing table rather than inventing a
second one. This was explained to the user before implementation, not silently decided.

## What was built
- `app/storage.py`:
  - `contacts.segment` column (`'normal'` default, `'vip'` also storable; `'blocked'` is
    deliberately NEVER written here -- see below). Added via `ALTER TABLE ... ADD COLUMN`
    on first use for any pre-1.9 `contacts` table (checked via `PRAGMA table_info`), so an
    upgrade from v1.8.0 preserves every existing label and note.
  - `get_contact_segment(chat_id)`: checks `is_reply_exception` FIRST (returns `"blocked"`
    immediately, no `contacts` table touch at all); otherwise reads the stored column
    (default `"normal"`).
  - `set_contact_segment(chat_id, segment)`: `"blocked"` → calls the existing
    `add_reply_exception` and resets the stored column to `"normal"`; `"vip"`/`"normal"`
    → calls `remove_reply_exception` (a contact cannot be both blocked and anything else)
    and stores the choice.
  - `get_contact`/`list_contacts` updated to merge blocked status in, including
    synthesizing a minimal `ContactInfo` for a contact blocked purely through the legacy
    panel (no `contacts` row of its own) -- so the new panel's list view can show them too.
  - **The fix that was not in the original decision, found while implementing it:**
    `add_reply_exception` itself (called by BOTH the older panel and the new
    `set_contact_segment`) now also resets a stale `"vip"` column value to `"normal"`.
    Without this, blocking a VIP contact through the OLDER "🚫 استثناهای پاسخ" panel
    (which calls `add_reply_exception` directly, bypassing `set_contact_segment`
    entirely) and later unblocking them through that SAME older panel would leave the
    stored `contacts.segment` column untouched at `"vip"` -- so the contact would
    silently reappear as VIP, having never gone through the new panel at all. This
    directly violates "no two parallel, independently-managed mechanisms" even though
    the user's decision was specifically about not building a *second table* -- the
    deeper intent (one consistent state, regardless of entry point) required this fix.
    Caught, reasoned through, and fixed before writing a single test, then verified by a
    dedicated regression test.
- `app/models.py`: `ContactInfo.segment: str = "normal"`.
- `app/services/auto_reply.py`: the ONE new behavioural branch. Inside the existing
  `if status.min_interval_seconds:` gate, a VIP contact (via `get_contact_segment`) skips
  the interval check entirely. Looked up defensively (`getattr(self.db,
  "get_contact_segment", None)`, matching the project's own convention for other optional
  storage methods) and wrapped in try/except so a lookup failure falls back to the
  pre-existing behaviour (enforce the interval) rather than failing the whole message.
  The lookup is *inside* the `if status.min_interval_seconds:` block, so a bot that never
  configures a minimum interval pays zero extra queries per message.
- `app/keyboards/admin.py` / `app/handlers/contacts_panel.py`: segment buttons (normal /
  ⭐ VIP / 🚫 مسدود) in the contact view, badges in the list view, forged-input validation
  on the `chat_id|segment` callback key.
- Docs: `docs/BASIC_CRM.md` "Segments" section; `SECURITY.md` section 3b corrected (the
  v1.8.0 claim "the business engine never reads the contacts table" is no longer fully
  true) and extended with threats T22a (the VIP effect itself) and T23a (the cross-panel
  consistency fix); `CHANGELOG.md`/`VERSION` (1.9.0).
- Tests: `tests/test_contact_segment_behavior.py` (6 cases covering the VIP exemption,
  non-VIP isolation, reverting VIP, interaction with blocking, and the zero-overhead
  case); 9 new cases appended to `tests/test_contacts_storage.py`.

## Verification status -- read before trusting this
No `aiogram`/`aiosqlite` in this sandbox (as with every other feature this session). What
makes this one different: the segment unification logic is PURE SQL/Python with no
Telegram dependency, so it was reimplemented against plain stdlib `sqlite3` (available
here) and genuinely executed, including the exact regression scenario the cross-panel fix
addresses:
```
set_contact_segment(X, "vip")        -> get_contact_segment(X) == "vip"       [verified]
add_reply_exception(X)  # OLDER panel's own call, not through set_contact_segment
                                      -> get_contact_segment(X) == "blocked"   [verified]
remove_reply_exception(X)  # OLDER panel's own call
                                      -> get_contact_segment(X) == "normal"    [verified,
                                         NOT "vip" -- this is the bug that was fixed]
```
Also verified for real: blocking a contact with no `contacts` row fabricates no row;
`get_contact`/`list_contacts` correctly surface a legacy-blocked contact with a
synthesized entry; setting a label never changes the stored segment and vice versa.

NOT executed (needs `aiogram`/`aiosqlite`): the full pytest files end to end, and the VIP
exemption's actual effect inside `BusinessMessageEngine` (which needs the real engine's
claim/session machinery, not just the storage layer). `tests/test_contact_segment_behavior.py`
was written to exercise exactly that path and reviewed carefully against the real engine
code, but run it before trusting it:
```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q -ra tests/test_contact_segment_behavior.py tests/test_contacts_storage.py \
                        tests/test_contacts_panel.py
python -m pytest -q -ra      # full suite -- confirm zero new failures/errors
```

## Known limitations / explicitly out of scope
- No bulk segment assignment (e.g. "mark these 10 contacts VIP at once").
- The "در حال نوشتن…" (typing pause) exemption and the "even outside working hours"
  exemption for VIP, both offered as options in the earlier decision step, were NOT
  chosen by the user and were not implemented. Only the minimum-interval exemption was
  built.
- `scripts/backup.sh`/`scripts/restore-platform.sh` needed no changes: `contacts.segment`
  lives inside `main.sqlite3` (and each tenant database), already backed up/restored as a
  whole, same reasoning as the original basic-CRM report.
