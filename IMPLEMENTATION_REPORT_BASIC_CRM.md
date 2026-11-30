# IMPLEMENTATION_REPORT.md — Basic CRM: Contact Notes/Labels (v1.8.0)

## Scope
Second item from the master brief's section 11 ("AI-powered CRM", "Contact segmentation").
Deliberately split in the decision step before implementation: this delivers owner-authored
contact metadata only (notes/labels), not sentiment analysis or AI-derived segmentation --
those were identified up front as requiring a separate, explicit privacy decision (store a
label *derived from* customer message content, or not), which was not asked for in this
turn. See the decision log earlier in this conversation.

## What was built
- `app/models.py`: `ContactInfo` dataclass (chat_id, label, note, updated_at).
- `app/storage.py`: additive `contacts` table + `get_contact`, `list_contacts`,
  `set_contact_label`, `set_contact_note`, `delete_contact`. Same additive-table pattern as
  `ai_settings`/`reply_behaviour` (created on demand, no schema-version bump).
- `app/keyboards/admin.py`: `contacts_keyboard` (list), `contact_view_keyboard` (one
  contact's actions); new `Action.CRM*` identifiers; a "👥 یادداشت مخاطبین" button added to
  `panel_menu_keyboard()`.
- `app/handlers/contacts_panel.py`: the panel itself -- list, add-by-chat-ID, view,
  edit-label, edit-note, delete. Registered unconditionally from `create_admin_router`
  (unlike the AI panel, this needs no external engine), so it is present on every bot.
- `docs/BASIC_CRM.md`, `SECURITY.md` section 3b (threats T21-T24), `CHANGELOG.md`/`VERSION`
  (1.8.0).
- Tests: `tests/test_contacts_storage.py`, `tests/test_contacts_panel.py`.

## Design decisions worth flagging
1. **No behavioural effect, by design.** The business message engine
   (`app/services/auto_reply.py`) has no import of, or call into, the contacts storage
   methods or `contacts_panel.py`. A label is purely informational. This was a deliberate
   boundary, not an oversight -- changing reply behaviour based on a label is a reasonable
   follow-up feature, but it is a different, separately-justified decision (e.g. "should a
   VIP label skip the minimum reply interval, and who decides what VIP means") and was not
   requested in this turn.
2. **Re-adding an existing contact must never silently erase data.** The naive
   implementation (always calling `set_contact_label(chat_id, "")` on "add") would reset an
   existing contact's label to empty every time the owner re-entered the same chat ID --
   caught and fixed before writing tests: the add flow now checks for an existing row first
   and only creates a fresh blank one when the contact is genuinely new.
3. **Label vs. note are independent columns, each upserted independently.** Setting a label
   never touches the note column and vice versa (verified by
   `test_updating_label_does_not_erase_an_existing_note`), avoiding a classic
   accidental-overwrite bug in a "set one field of a multi-field row" API.

## Verification status -- read before trusting this
This sandbox has no `aiogram` or `aiosqlite` installed (same limitation recorded for every
other feature in this session). What was genuinely done:
- The pure validation logic (whitespace collapsing for labels, the 32/500-character limits)
  was extracted and executed directly against real inputs, including the boundary cases
  (exactly at the limit, one over), before being committed to `app/storage.py`. All passed
  as expected.
- Every file was checked with `py_compile` (125 project `.py` files, zero errors) and
  reviewed against the project's own established conventions
  (`app/handlers/admin_panel.py`'s exceptions panel, `app/handlers/schedule_panel.py`'s
  text-input dispatch pattern) rather than invented from scratch.
- `tests/test_contacts_storage.py` and `tests/test_contacts_panel.py` were written to
  mirror the project's existing test style exactly (the former:
  `unittest.IsolatedAsyncioTestCase` + `tempfile.TemporaryDirectory`, matching
  `tests/test_ai_storage.py`; the latter: the shared `admin` fixture + `data()`/`texts()`
  helpers, matching `tests/test_schedule_panel.py`) but were **not executed** -- neither
  `aiosqlite` nor `aiogram` is available here.

Required before trusting or releasing this:
```bash
python -m pip install -r requirements-dev.txt
python -m compileall -q app scripts tests
python -m pytest -q -ra tests/test_contacts_storage.py tests/test_contacts_panel.py
python -m pytest -q -ra      # full suite -- confirm zero new failures/errors
ruff check app scripts tests
```

## Known limitations / explicitly out of scope
- No bulk import/export of contact notes.
- No search/filter in the contact list (fine at small scale; would need pagination for a
  business with hundreds of noted contacts -- not attempted here).
- Sentiment analysis and AI-derived contact segmentation were explicitly deferred (see
  Scope above) pending a privacy decision the user has not yet made.
- Labels/notes are not included in `scripts/backup.sh` / `scripts/restore-platform.sh` as a
  *separate* concern because they do not need to be: they live inside `main.sqlite3` (and
  each tenant database), which both scripts already back up and restore as a whole. No
  script change was needed or made for this feature.
