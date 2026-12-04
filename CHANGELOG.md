## [1.9.3] - 2026-11-30

## [1.9.5] - 2026-12-04
### Fixed
- **SEC-03: removed the beta/`--allow-unverified` update channel entirely** (updater script, CLI flags, and the interactive update menu). Only verified stable releases (SHA-256 + GitHub build attestation) can be installed from now on; a new test (`tests/test_update_beta_removed.py`) fails CI if it reappears.

## [1.9.4] - 2026-12-04
### Fixed
- **SEC-02: pinned the README bootstrap installer URL to the release tag instead of the mutable `main` branch.** A new test (`tests/test_readme_bootstrap_pinned.py`) now fails CI if a future release forgets to update the pin.
### Changed
- **Confirmed on a real server: the v1.9.2 fixes hold.** A second full `pytest` run
  (same Python 3.12.3 / aiogram 3.34 / aiosqlite environment) reported
  **900 passed, 1 skipped, 0 failed** -- the first fully green run of this session's
  cumulative changes (v1.6.2 through v1.9.2: rate-limit auto-retry, the AI reply engine,
  the AI key backup/restore fix, basic CRM, and contact segments). The 1 skip is
  `tests/test_updates.py:442`, pre-existing and unrelated (a root-ownership check that
  does not apply when the whole suite is run as root; it is itself covered by a separate
  root-specific test).
- Cleaned up 3 harmless `PytestWarning`s surfaced by that run: `tests/test_ai_providers.py`
  applied a module-wide `pytestmark = pytest.mark.asyncio` that also matched its 3 purely
  synchronous tests (`test_heuristic_confidence`, `test_get_provider_resolves_all_three`,
  `test_get_provider_rejects_unknown_name`), which pytest-asyncio correctly flagged as
  unnecessary. Replaced with `@pytest.mark.asyncio` on each of the file's 9 actually-async
  tests individually; no test logic changed, no behaviour changed, purely a warning-free
  test file. `ruff check` and `pip-audit` were not re-run against this version in this
  environment; include them in the next server verification pass.

## [1.9.2] - 2026-11-30
### Fixed
- **Real bug, found by the FIRST actual pytest run of this session on a real server
  (Python 3.12, aiogram 3.34, aiosqlite installed): `get_contact`/`list_contacts`/
  `get_contact_segment` silently lost every pre-existing contact's label and note on a
  database created before the `segment` column existed (v1.8.0).** The read path caught
  `OperationalError: no such column: segment` and treated it as "no rows", when it should
  have upgraded the table in place (the same `ALTER TABLE` the write path already ran)
  and then actually read the data. A v1.8.0 → v1.9.x upgrade could make every existing
  contact's notes invisible through the panel until an unrelated write happened to touch
  that contact first. Fixed with a shared `Database._fetch_contacts` helper used by all
  three read methods: on `no such column`, upgrade once and retry; on `no such table`
  (nothing has ever been created), correctly return no rows without attempting an upgrade.
  Regression test: `tests/test_contacts_storage.py::
  test_contacts_table_upgrades_in_place_when_segment_column_is_missing` (previously
  failing for the right reason; now passes against the fix).
### Changed
- Two test-only corrections surfaced by the same real pytest run, with no production code
  implicated:
  - `tests/test_ai_panel.py` and `tests/test_contacts_panel.py`'s shared `texts()` helper
    only captured `SendMessage`/`EditMessageText` calls; every admin-panel refusal in
    this codebase is shown as a callback alert (`AnswerCallbackQuery`, via
    `deps.answer(..., show_alert=True)`), which the helper never looked at. Four tests
    failed purely because of this test-only blind spot, not a behaviour problem. Fixed
    by adding `"AnswerCallbackQuery"` to the filter, matching the convention already used
    by `tests/test_library_callbacks.py::_answers`.
  - `tests/test_contacts_storage.py::
    test_blocking_a_contact_with_no_contacts_row_creates_none` asserted
    `get_contact(...)` returns `None` for a legacy-blocked contact with no row -- directly
    contradicting the (correct, deliberately designed, and separately tested)
    `test_get_contact_reports_segment_for_a_blocked_contact_with_no_row` a few lines below
    it. Corrected to assert what the test's own name and docstring actually describe: no
    **row** is created in the `contacts` table, while `get_contact` still returns a
    synthesized `ContactInfo` (this was verified against the real design with a plain-
    `sqlite3` reproduction before v1.9.0 shipped; the test assertion itself was simply
    backwards).
### Verification
- This is the first release in this session actually run against a real `pytest`
  (Python 3.12.3, pytest 9.2.0, `aiogram`/`aiosqlite` genuinely installed) rather than
  only `py_compile` and standalone logic reproductions. First full run: 6 failed out of
  901 collected (894 passed, 1 skipped, 22 subtests passed); all 6 diagnosed above --
  1 real production bug, 1 contradictory test assertion, 4 instances of the same
  test-helper blind spot. All fixes applied here must be re-run to confirm a fully green
  suite; that result is not yet in hand as of this entry.

## [1.9.1] - 2026-11-30
### Added
- **The two remaining VIP exemptions.** v1.9.0 shipped only the minimum-reply-interval
  exemption; this adds the other two options from the original decision:
  - A VIP contact is now also exempt from a **status's own hour window**
    (`active_from_hour`/`active_to_hour`) -- they get a reply even when the status is
    configured to answer only during/outside certain hours. (This is the per-status
    window, not the owner's separate global working-hours schedule from v1.6 -- VIP does
    NOT bypass that one; see `docs/BASIC_CRM.md` "Segments".)
  - A VIP contact now sees **no typing pause**: an immediate reply, with no
    "در حال نوشتن…" indicator, even when the owner configured one.
  - The segment lookup (`get_contact_segment`) was refactored into a single lazy, cached
    closure shared across all three gates (hour window, minimum interval, typing pause):
    it runs at most ONCE per message, only the first time one of the three would
    otherwise have refused or delayed the reply. A bot using none of those three settings
    -- or whose contact never actually triggers one -- pays zero extra database queries.
    A failed lookup fails safe: every gate falls back to fully enforced, never to "assume
    VIP".
  - Tests: `tests/test_contact_segment_behavior.py` gained 6 new cases covering the hour
    window exemption (and its non-VIP baseline), the typing-pause exemption (and its
    non-VIP baseline), the single-shared-lookup guarantee (verified by call-counting), and
    the fail-safe behaviour when the lookup itself breaks. The exact control-flow shape
    (lazy caching across three call sites, fail-safe on exception) was reproduced and
    genuinely executed against plain Python in the environment this was built in before
    being committed, in addition to the pure `_hour_allowed` boundary cases.

## [1.9.0] - 2026-11-30
### Added
- **Contact segments: VIP / normal / blocked, with one deliberate behavioural effect.**
  Extends the v1.8.0 basic CRM panel ("👥 یادداشت مخاطبین") with a tri-state segment per
  contact:
  - **مسدود (blocked)** -- NOT a new mechanism. Unified with the pre-existing
    "🚫 استثناهای پاسخ" gate (`reply_exceptions` table / `add_reply_exception`): choosing
    "blocked" from either panel drives the same single table, so there is exactly one
    place that remembers a blocked contact. `add_reply_exception` itself now also resets
    any stored "vip" flag to "normal" (closing a cross-panel consistency gap found and
    fixed before release: blocking/unblocking a VIP contact through the OLDER exceptions
    panel, bypassing the new segment control, could otherwise silently resurrect their
    VIP status once unblocked -- see `tests/test_contacts_storage.py::
    test_legacy_block_unblock_cycle_never_resurrects_a_stale_vip_flag`).
  - **⭐ VIP** -- the one new behavioural effect: exempt from a status's minimum reply
    interval (`min_interval_seconds`) in `app/services/auto_reply.py`. Every message gets
    a fresh reply regardless of how recently the contact was last answered. The segment
    lookup only runs when a status actually configures `min_interval_seconds`, so a bot
    that never uses that setting pays zero extra cost per message.
  - **عادی (normal, default)** -- no behavioural change from pre-segment releases.
  - New `contacts.segment` column, added in place (`ALTER TABLE ... ADD COLUMN`) the first
    time any contacts method runs on a pre-1.9 database; existing labels/notes are
    preserved. `ContactInfo.segment` (new field), `Database.get_contact_segment` /
    `set_contact_segment` (the single unified API), new admin-panel segment buttons
    (`app/handlers/contacts_panel.py`, `app/keyboards/admin.py`).
  - Labels and notes themselves still have NO behavioural effect -- only the segment does.
    See `docs/BASIC_CRM.md` "Segments" and `SECURITY.md` section 3b (threats T22a, T23a).
  - Tests: `tests/test_contact_segment_behavior.py` (the VIP exemption and its
    boundaries), plus new cases appended to `tests/test_contacts_storage.py`. The core
    unification logic (block/VIP/normal transitions, the legacy-panel regression above,
    the `get_contact`/`list_contacts` merge for a legacy-blocked contact with no row) was
    reimplemented with plain stdlib `sqlite3` and genuinely executed in this environment
    (no `aiosqlite` available); the full test files were written and syntax-checked but
    not run end to end -- see `docs/BASIC_CRM.md` "Verification status".

## [1.8.0] - 2026-11-30
### Added
- **Basic CRM: owner-authored contact notes and labels.** New admin panel, "👥 یادداشت
  مخاطبین" (under "🧰 امکانات پیشرفته"): a short label (<=32 chars) and a free-text note
  (<=500 chars) per contact, keyed by the same numeric Telegram chat ID the owner already
  uses for "🚫 استثناهای پاسخ". Deliberately scoped to pure reference data:
  - Every value is typed in by the owner through the admin panel; nothing is ever read
    from, or derived from, a contact's own messages (see `SECURITY.md` section 3b, new
    threats T21-T24).
  - Does **not** change auto-reply behaviour -- the business message engine
    (`app/services/auto_reply.py`) never reads the new `contacts` table. A chosen-later
    feature to let a label change behaviour (e.g. a VIP segment skipping the minimum
    reply interval) would be a separate, explicitly-decided change, not implied by this
    one; sentiment analysis of customer messages was considered and deliberately NOT
    built in this release because it would require a privacy decision (store a label
    derived from message content, or not) that was not asked for here.
  - New additive table `contacts` (`app/storage.py`), created on demand like
    `ai_settings`/`reply_behaviour` -- no schema-version bump, so a rollback to an earlier
    release is unaffected. Setting only the label or only the note never erases the other.
    Re-adding an already-known contact never wipes what was already recorded about them.
  - New module `app/handlers/contacts_panel.py`; new keyboards in `app/keyboards/admin.py`
    (`contacts_keyboard`, `contact_view_keyboard`); new `ContactInfo` dataclass in
    `app/models.py`.
  - See `docs/BASIC_CRM.md` for the full panel flow and verification status
    (`tests/test_contacts_storage.py`, `tests/test_contacts_panel.py` -- written and
    syntax-checked; the pure validation logic was executed directly in this environment,
    but the full suites need `aiosqlite`/`aiogram`, not installed here; run them before
    relying on this feature).

## [1.7.1] - 2026-11-30
### Fixed
- **AI provider key now backed up and restored correctly.** v1.7.0 shipped the AI reply
  engine's encryption key (`ai-provider.key`) without updating `scripts/backup.sh` /
  `scripts/restore-platform.sh`, unlike the equivalent, already-handled `tenant-token.key`.
  Both scripts now treat `ai-provider.key` the same way: included inside the encrypted
  platform archive when kept locally (the default); excluded (fingerprint-only in the
  manifest) when `ZIKO_AI_KEY_FILE` points outside the data directory, exactly like
  `ZIKO_TENANT_KEY_FILE` already does. `scripts/verify_platform.py::verify_manifest` gained
  the matching `ai_key` manifest-entry validation (malformed entry, and an external-key
  claim that conflicts with a locally-present file), with new regression tests in
  `tests/test_platform_manifest.py` that were genuinely executed against the real function
  in this environment (pure Python, no aiogram/aiosqlite needed) -- all 8 tests in that
  file, the 4 pre-existing ones and 4 new ones, pass.
- Restore additionally validates that an extracted `ai-provider.key` parses as one or more
  valid Fernet keys before anything is swapped in; it does not (and is not claimed to)
  decrypt every bot's stored AI provider API key during restore -- see
  `docs/AI_INTEGRATION_GUIDE.md` "Known limitations" for why that further step was left out.

## [1.7.0] - 2026-11-30
### Added
- **Optional AI reply engine (opt-in, off by default).** Each bot (master and every child
  bot independently) can now answer Business messages using Anthropic Claude, OpenAI, or
  Google Gemini instead of (or in addition to, as a fallback target) its rule-based status
  reply. Configured from a new admin panel, "🤖 هوش مصنوعی": enable/disable, provider
  selection, API key (encrypted at rest, never echoed back), a confidence-threshold preset,
  a free-text system prompt, and a live "test connection" button.
  - New modules: `app/ai_key.py` (dedicated Fernet key, same rotation-safe pattern as
    child-bot tokens), `app/ai/providers.py` (Anthropic/OpenAI/Gemini HTTP clients behind
    one interface, one retry only on a transient failure, never on a 4xx),
    `app/ai/engine.py` (orchestration: settings -> decrypt -> provider -> confidence gate
    -> usage accounting, with every failure mode falling back to `None`, meaning "use the
    existing rule-based reply, unchanged"), `app/handlers/ai_panel.py` (admin UI).
  - New storage: `ai_settings` / `ai_usage` tables, additive like the schedule/brand tables
    (no schema version bump; a rollback to an earlier release simply never reads them).
    Aggregate usage counters only (calls, tokens, failures) -- no per-message record, no
    message content, ever.
  - **Privacy:** enabling this is the first time ZIKO sends message content outside the
    local machine (to the chosen provider, over HTTPS). The existing guarantee -- no
    message body is ever written to the database or logged -- is unchanged and newly
    regression-tested for this path (`tests/test_ai_privacy.py`). There is no conversation
    memory: each call sees only the current message. See `docs/AI_INTEGRATION_GUIDE.md`
    and `SECURITY.md` section 3a (new threats T15-T20) for the full privacy/security
    accounting, including why the "confidence threshold" is a heuristic (none of the three
    providers return a real confidence score) and not a safety filter.
  - Interacts with the v1.6.2 rate-limit auto-retry deliberately: a scheduled retry never
    calls the AI provider a second time for the same message (falls back to the rule-based
    reply instead), so the two opt-in features can never silently double the AI cost.
  - New dependency: `aiohttp` (already a transitive dependency of aiogram; now imported
    directly and pinned explicitly in `requirements.txt` / `pyproject.toml`).
  - See `docs/AI_INTEGRATION_GUIDE.md` for the verification status of this feature --
    substantial real verification was possible for the provider/engine/key-encryption
    logic (mocked HTTP, no live network), but the admin panel and storage layer tests
    require `aiogram`/`aiosqlite`, not available in the environment this was built in.

## [1.6.2] - 2026-11-30
### Added
- **Opt-in bounded automatic retry after a Telegram rate limit.** A `TelegramRetryAfter`
  is still recorded `REJECTED` immediately (the claim is never held while sleeping, per
  `MODULE1_CONTRACT.md` §6.4) -- this is unchanged and stays the default. New: set
  `ZIKO_RATE_LIMIT_AUTO_RETRY=1` to additionally schedule ONE automatic retry after
  Telegram's own cooldown (`retry_after`, capped by `ZIKO_RATE_LIMIT_MAX_RETRY_SECONDS`,
  default 30s), so a contact does not have to send a second message to be answered. The
  retry is a brand-new `claim_reply` reservation, so every existing safety gate (live
  session, enabled connection, expired lease, at-most-once) applies to it unchanged; it is
  never attempted after a partial send, and at most one retry is scheduled per reservation
  (no retry storms). Every pending retry is cancelled on shutdown
  (`BusinessMessageEngine.aclose()`, called from `app/main.py` and `app/tenant_bots.py`).
  Off by default: existing deployments and the full pre-existing test suite are
  unaffected. See `tests/test_rate_limit_retry.py` and `SECURITY.md` T13.

## [1.6.1] - 2026-11-28
### Fixed
- **Typing pause skipped, reply sent instantly.** The schedule/typing settings were read
  inside a write transaction (`BEGIN IMMEDIATE` + DDL) on every incoming message. When the
  database was busy the read failed and the engine silently fell back to "no pause".
  It is now a plain read (tables are created only if missing), retried once on failure.
- Failures are now visible in the logs: `Reply behaviour typing_delay=…` on every reply,
  and refused chat actions / unavailable schedule are logged as warnings (were debug).

## [1.6.0] - 2026-11-26

### Added
- **Typing pause.** Before an auto-reply, the owner's chat shows "typing…" (or "choosing a
  sticker…") for 2, 4 or 7 seconds, slightly longer for long texts (max 10 s). Renewed every
  4.5 s so the indicator never disappears. Off by default. A refused chat action never stops
  the reply.
- **Weekly working hours and holidays.** Per weekday (Saturday-Friday) hours such as `9-17`,
  `9:30-18`, overnight `22-2`, `تعطیل` or `24`; one-tap preset Sat-Wed 9-17, Thu 9-13, Fri off.
  Holidays as Solar Hijri dates or ranges (`۱۴۰۵/۱۲/۲۵ تا ۱۴۰۶/۰۱/۱۳`), max 30, past ones pruned.
  Reply mode: always (default), only outside working hours, or only during working hours.
  Uses the owner's timezone.
- Owner panel: main-menu button "⏰ زمان‌بندی و تایپ" with a live line saying whether a reply
  goes out right now and why. `/diagnose` reports `schedule_closed` / `schedule_open`.
- `app/schedule.py` (pure logic + Jalali calendar), `app/handlers/schedule_panel.py`,
  `tests/test_schedule.py`, `tests/test_schedule_panel.py`.

- **Daily owner report.** Main-menu button "📊 گزارش روزانه": on/off (off by default), send
  hour 9/13/18/21/23 (owner's timezone), preview now. One Persian message per day with the
  last 24 hours: incoming messages, contacts, replies sent, failed/uncertain, trend vs the
  previous 24 hours, and auto-reply on/off. Counts only; no message text, names or chat ids.
  At most once per day (day claimed before sending; failed send released and retried; owner
  who blocked the bot is not retried that day). Runs inside each child poller and stops with it.
  `app/daily_report.py`, `app/handlers/report_panel.py`, table `daily_report` (on demand),
  `tests/test_daily_report.py`.
- **Store and support names.** Owner settings (👤 تنظیمات مالک) gain "🏪 نام فروشگاه" and
  "🎧 نام پشتیبانی". `{store_name}` and `{support_name}` in replies now use them; when empty
  they fall back to the owner name (the 1.5 behaviour), then to «فروشگاه ما» / «تیم پشتیبانی».
  Max 64 characters, no `{ } < >`; `-` clears. Table `brand_names` (on demand).
  `tests/test_brand_names.py`.

### Maintenance
- **`ziko logs errors [--since 24h] [--bot ID] [--json]`**: warnings and errors from master.log
  and every child-bot log, grouped by cause (token rejected, polling conflict, flood wait,
  Business Mode off, network, database locked, disk full, permissions, ...), each with count,
  bots, last seen, a redacted sample and a concrete fix. Exit 0 none, 1 warnings, 2 errors.
  Also in the interactive menu: Logs > Error summary. `app/error_center.py`.
- **Scheduled backups**: `sudo ziko backup schedule on [--time 03:30] [--keep-days 14]`,
  `off`, `status`. A systemd timer runs the existing encrypted `ziko backup` daily
  (Persistent: a missed run happens at next boot), then `ziko backup prune`. Off by default.
  `ziko backup prune [--keep-days N] [--dry-run]` deletes only scheduled backup files older
  than N days and always keeps the newest 3 of each kind; pre-update backups and code
  snapshots are never touched. Rollback-safe: the prune step is optional in the unit.
  uninstall.sh removes the timer. `app/backup_schedule.py`.

### Fixed
- **Sticker replaced the text** (found on staging): a reply stored only as text has no step
  rows (the engine falls back to its text). "🎭 استیکر پاسخ" then stored the sticker alone,
  so the customer got only the sticker, and "remove stickers" refused to work. The sticker
  panel now starts from what is really sent (the text), appends the sticker, and removal
  restores the text. Regression test added; two tests that passed only because of the bug
  now check what the customer receives.
- **Lost platform alerts**: an alert was marked as sent before delivery, so if it reached no
  admin (network down, admin never started the bot) it was never sent again. Now the
  decision is undone and the alert is retried at the next check; a delivery to at least one
  admin counts as sent.
- **Security audit false FAIL**: the updater's `code-<version>-<stamp>.tar.gz` rollback
  snapshots (program files only) were reported as unencrypted backups. They are now listed
  as "code snapshots: ok". Real plaintext backups still FAIL, and the fix line now prints the
  exact `rm -i` command.

### Safety
- Defaults reproduce 1.5.x exactly (always reply, no pause). Settings live in new tables
  created on first use (`reply_behaviour`, `working_hours`, `holidays`); no schema bump, so
  rolling back to 1.5.x keeps working (the tables are ignored).
- Schedule is checked before any delivery claim: a skipped message leaves no delivery row.
- The pause runs after the claim and before the re-check: if the owner switches auto-reply
  off during the pause, the claim is released and nothing is sent. Cancellation during the
  pause releases the claim (nothing was sent yet), so at-most-once delivery is unchanged.

## [1.5.6] - 2026-11-26

### Reply library
- Previews no longer show an invented name ("Sara"): variables appear as labels such as
  ‹نام مخاطب› and ‹شماره سفارش›, with a note that the real name is filled in per contact.
- Texts rewritten to be practical: they say exactly what the customer should send
  (numbered checklists for orders, payments, VPN problems) and no longer use
  {store_name}/{support_name}, which defaulted to the owner's own name.
- Fixed "دوست عزیز عزیز" / "مشتری گرامی عزیز" when a contact has no name: library texts
  use {name|} and an empty value leaves no stray space before punctuation.
- New categories: shipping (ارسال و تحویل) and price inquiry (استعلام قیمت); 73 messages.
  Your original example texts are unchanged; message ids are stable (favourites keep working).

### Added
- Child bot main menu: "🎭 استیکر پاسخ". Send a sticker and it is appended to the active
  reply (sent after its text, through the Business connection, like other sticker steps).
  "🗑" removes the sticker steps again; text steps are never changed. Max 10 steps.
- Reactions on the contact's message are not possible: Telegram's setMessageReaction has
  no business_connection_id, so a Business bot cannot react on the owner's behalf.

## [1.5.5] - 2026-11-26

### Changed
- Child bots: Telegram creates every bot with Business Mode off, and the Bot API cannot
  switch it on, so Chatbots showed "This bot doesn't support Secretary Mode yet". ZIKO now
  reads `can_connect_to_business` (getMe) and, while it is off:
  - the master's "bot connected" message starts with the @BotFather steps;
  - the child bot's first `/start` guide shows them first;
  - Diagnose reports `business_mode_off` as the first blocker with the exact steps.
  The value is cached for 60 s and re-read when the owner presses "check".
- An "⚙️ باز کردن @BotFather" button is shown in all three places while Business Mode is
  off (or unknown, for the master's message), and the child guide names the exact bot.
- Telegram offers no API to switch Business Mode on (no setMyModes; managed-bot creation
  takes only name, username and manager), so the owner still turns it on once.

## [1.5.4] - 2026-11-26

### Fixed
- An owner whose child bot was deleted in @BotFather (or whose token was revoked) was locked
  out: the disabled bot stayed registered, so neither a new bot nor a re-created one could
  be connected. Now, when Telegram rejects the old bot's token, it is replaced in the same
  transaction; a bot disabled on purpose (token still valid) still blocks, with a clear
  message. Re-connecting the same bot with a new token re-enables it.

## [1.5.3] - 2026-11-26

### Changed
- Master bot: creating a child bot needs no command. `/start` shows "✨ ساخت ربات جدید" and
  "🔗 اتصال ربات موجود" buttons; the master admin menu has "✨ ساخت ربات زیرمجموعه".
  After a bot is connected, the master announces it with an "open bot" button.
- Child bot: the first `/start` before the Business connection exists shows a 3-step
  onboarding guide (connect, choose a reply, switch on) with a "check" button.
- Connection guide no longer claims Telegram Premium is required (it is not, since 2026).
- Child bot answers `/start` with exactly one message (the onboarding guide links to the menu).
- Terminal dashboard: redesigned header, Telegram / System / Bots panels and a 6 x 2 card
  menu on wide terminals; below 120 columns the menu is compact (one line per item).

## [1.5.2] - 2026-11-26

### Updates and backups without an extra command
- `sudo ziko` -> Update (and `ziko update`, `ziko update rollback`, Backup now) no longer
  need `export ZIKO_AGE_RECIPIENT=...`. The backup key is taken, in this order, from the
  environment, from `ZIKO_AGE_RECIPIENT` in `/etc/ziko-assistant/ziko.env`, or derived from
  the root-only identity `/etc/ziko-assistant/backup-age-identity` with `age-keygen -y`.
- Derivation only uses an identity that is a regular, root-owned file with mode 0400/0600.
  A configured key that does not match the identity is refused, because backups made with
  it could not be decrypted on this server. Only the public key is printed, shortened.
- `--check` (read-only) still needs no key. Backups stay mandatory and encrypted.

### Fixed
- **Child bots created with /create_bot were never registered** (critical, since 1.4.x).
  The managed-bot handler was attached to `dispatcher.update`, which aiogram never calls
  for it (its own catch-all update handler runs first), so Telegram's `managed_bot`
  update was logged as "not handled": no registration, no polling, no answer to `/start`.
  It now uses the typed `managed_bot` observer; a test feeds a real update through the
  real Dispatcher. Bots created before this fix must be re-created or connected with
  their token (see below).
- Reply library: Back on the first library screen opened the Advanced panel; it now
  returns to the main menu.
- Managed bot creation: a refusal because the owner already has a ZIKO bot is now logged
  (`reason=UserAlreadyHasBot`); before, the new bot disappeared without a log line.

## [1.5.1] - 2026-11-26

### Terminal panel (`sudo ziko`)
- New home screen, refreshed on every return to the menu and with `r`:
  - **Telegram**: Bot API state from the service's own telemetry, TCP ping to
    `api.telegram.org` with 🟢 good / 🟡 slow / 🔴 very slow, a ping sparkline for this
    session, master bot, child bots running / failed / queued, last successful API call,
    HTTP 429 count since the service started.
  - **System**: CPU and RAM bars (green / yellow / red) with session sparklines, load
    average, disk, network rx/tx per second, and the service's own RAM and CPU.
  - **Bots**: every bot with its state, API latency (p50) and reason.
- Main menu as a grid with emoji. New entries: **Tenants** (child bot status, inspect one
  bot), **Security** (audit, rotate key, move key; the last two still ask you to type
  ROTATE / MOVE), **Live Monitor** (`11` or `m`, full screen, refresh every 2 s, Ctrl+C to
  return). These features existed as commands since 1.5.0 but were not in the menu.
- Values that cannot be measured show `n/a`; nothing is estimated. Terminals without
  emoji/Unicode get a plain ASCII version.
- "Last backup" now finds encrypted backups (`ziko-*.sqlite3.age`); before, it always
  showed none.

### Fixed: updater could not install a release (critical)
- Under `umask 077` the extracted release was readable by root only. The staged
  `backup.sh`, run as the service user, failed with "Permission denied", and after deploy
  the service could not read `/opt/ziko-assistant/VERSION`, so the update rolled back.
  Now: the work directory is traverse-only (`711`; database copies inside stay `0600`),
  the staged release and the deployed code are `u=rwX,go=rX` (root-owned, read-only for
  the service), the manual rollback path does the same, and the updater works from `/`.

### Upgrade note
- The updater that runs is the one **already installed**. Servers on 1.5.0 or older still
  have the bug above; for that one update, run the corrected updater from the new
  release (see `docs/UPGRADE_1.5.1.md`). From 1.5.1 on, `ziko update` works normally.

## [1.5.0] - 2026-11-26

Upgrade notes and every behaviour change: see `docs/MIGRATION_1.5.md`.
Test status of this release: see `docs/RELEASE_1.5.0_TEST_REPORT.md`
(Ubuntu 24.04 staging: 588 passed, 0 failed, 10 root-only skips that pass under sudo).

### Fixed before release (found in staging validation)
- Reply library: category and page were packed into one callback field with `:`, which
  aiogram rejects; opening any library group failed. Now a typed `LibCB(action, item, page)`;
  library ids are validated (`[a-z0-9_.]{1,32}`, payloads stay under 64 bytes); malformed
  or forged library buttons are answered and change nothing.
- Child bots: "running" is set in one guarded place and only after Telegram answered
  `getUpdates` with a healthy watchdog. Unexpected errors are logged with their exception
  class, a redacted message and a traceback (never the token). Restart waits have a
  0.25 s floor, so a failing bot can no longer restart in a tight loop.
- Benchmark: `scripts/benchmark.py` now imports the app when run from the repository root,
  reports every suite as passed / invalid / failed / not run, and exits non-zero on a
  duplicate or missing reply (3), a crash (4) or a suite that could not run with
  `--strict` (5). CI runs it with `--strict`.
- Release notes now contain only the section for the tagged version.

### Fixed: child bots that never answered `/start` (critical)
- Root cause: aiogram 3.34 retries every failing `getUpdates` forever and never raises, so a
  revoked token, a 409 polling conflict or a leftover webhook left the bot "running" while
  receiving nothing. Measured on v1.4.3: 197 polls in 3 s, tenant not disabled, no admin notice.
- New `app/bot_lifecycle.py`: polling watchdog, explicit states
  (QUEUED/STARTING/RUNNING/BACKOFF/FAILED/STOPPED), English error codes, Persian owner texts.
- Startup is verified: `getMe` must return the registered bot id, then `deleteWebhook`
  (pending updates kept), then polling. RUNNING only after Telegram answers `getUpdates`;
  a bot whose latest poll failed is reported `degraded`.
- Token rejected / bot deleted / token of another bot: tenant disabled, admins told.
  409 conflict: back off 30 s and recover, never disabled. The inner polling task is
  always stopped on exit (no duplicate pollers).

### Security
- Token key can live outside the data directory: `ziko security move-key`
  (`/etc/ziko-assistant/tenant-token.key`, root:ziko 0640). It is then excluded from
  platform backups (fingerprint only). Fresh installs use this layout.
- `ziko security rotate-key`: crash-safe re-encryption of every child-bot token (multi-key file).
- `ziko security audit`: permissions, systemd hardening, key location/age, backups,
  leaked tokens in logs. Read-only; exit 0/1/2.
- Beta updates require explicit consent (`--allow-unverified` / typing `UNVERIFIED`).

### Updates
- `ziko update` (check, notes, confirm, install), `check` (exit 10 = update available),
  `stable`, `beta`, `history`, `logs [RUN_ID]`, `verify [--record]`, `rollback [--to V] [--with-data]`.
- `update.sh` writes a JSON update journal and an install manifest; rollback reuses the
  updater's lock, backup, snapshot and health-check, and refuses code-only rollback over a
  newer database schema. Release notes are stripped of terminal escape sequences.

### Monitoring and CLI (English only)
- `ziko monitor cpu|memory|disk|network|processes|database|telegram`, `ziko dashboard`,
  `ziko health` (cron exit codes), `ziko bots status`, `ziko bots inspect BOT_ID [--probe]`.
- Unmeasurable metrics are reported as "not measured", never estimated.
- Telegram telemetry (latency, failures, 429s) exported to `run/telegram-status.json` (0600);
  stale data is labelled STALE.
- CLI child-bot views use English reason codes only; Persian stays in Telegram.

### Telegram: owners
- `/diagnose`: every reason a reply is not being sent, with a Persian fix; readiness line
  on the main card; connection guide (`/help`) stating Telegram's real limits.
- Ready-made reply library: 68 Persian messages, 26 categories (store, VPN shop, live
  support, personal), preview, edit before saving, favourites, one-tap activation.
- Safe template variables: `{name} {customer_name} {store_name} {support_name} {order_id}
  {owner} {time} {date}`, with Persian fallbacks; an unresolved `{...}` never reaches a customer.
- Reply rotation (random or in order, 2-30 texts) chosen after the delivery claim, so
  at-most-once delivery is unchanged. Online/offline switch on the main menu.

### Telegram: platform admins
- `/platform` dashboard: every child bot, worst first, with one actionable reason,
  detail screen, enable/disable with confirmation. Shared background-refreshed cache.
- `/alerts`: proactive admin alerts (debounced, batched, rate-limited). **Off by default**
  (`ZIKO_PLATFORM_ALERTS=1`).

### Engineering
- `scripts/benchmark.py` with regression comparison; GitHub Actions CI (pytest, ruff,
  pip-audit, shellcheck) and release workflow, all actions pinned to full commit SHAs;
  Dependabot. 20 new pytest files.
- New dependency: `psutil`.

## [1.4.4] - 2026-11-25

### Fixed
- Fix release version validation.
- Synchronize the changelog with the release version.


## [1.4.3] - 2026-11-25

### Managed bots
- Every incoming `managed_bot` update is logged on arrival (`Managed bot update received owner_id=... bot_id=...`), before any handling, so missing child bots can be traced in the journal.
- Removed silent exits in the managed-bot handler: unexpected payloads and refused credential updates now log a warning.

## [1.4.2] - 2026-11-25

### Repository and installation
- Set the canonical repository to `ziko-freedom/ziko-auto-reply-bot` in the central release configuration and user-facing defaults.
- Reworked the GitHub installer to resolve the latest stable release and its actual assets through the GitHub API instead of assuming a `.tar.gz` filename.
- Added compatibility for the uploaded `ziko-assistant-1.4.1-version-fixed.zip` naming/layout; checksum, archive validation and GitHub Artifact Attestation remain mandatory.
- Updated Persian and English README files with the one-line latest-stable installer and clearer installation, update, backup and troubleshooting instructions.
- Added release-asset tests for the version-fixed ZIP naming convention.


### CI and release workflows
- GitHub Actions moved off Node.js 20: `actions/checkout` v7.0.1 and `actions/setup-python` v7.1.0 (both `node24`), and `actions/attest-build-provenance` v4.2.2 (its inner `actions/attest` v4.2.1 is `node24`). Pins are full commit SHAs read from the official repositories with `git ls-remote`.

### Uninstall
- `scripts/uninstall.sh` always removes the program, service, CLI links, configuration and backups.
- The database and all ZIKO data are deleted only after the operator types the exact database path shown by the script and then `DELETE DATABASE PERMANENTLY`. Any other answer, a missing terminal, or `--yes` keeps the database.
- When the database is kept, the whole data directory is kept (databases, tenant registry and its key) with the `ziko` user that owns it. Everything else is removed.
- The former `--purge-data` and `--remove-user` flags were removed; they allowed deletion without the database confirmation.

### Release and updater
- Release workflow builds `ziko-assistant-vX.Y.Z.tar.gz` and `.zip` plus `SHA256SUMS`, verifies them before publishing, and after publishing checks the GitHub Release API. A release with a missing, misnamed or corrupt archive fails the workflow.
- `scripts/release_asset.py` resolves the archive from the Release API, rejects releases without assets or with unsupported names, verifies SHA-256, layout, forbidden files and the embedded VERSION, and extracts safely for both formats.
- `scripts/update.sh` uses that helper for stable releases instead of a hard-coded file name.
- Tests cover: no assets, wrong asset name, missing checksum file, corrupt zip and tar.gz, checksum mismatch, unknown format, embedded VERSION mismatch, unsafe paths, forbidden files and missing required files.

### Replies (phase 4, storage and engine; admin panel pending)
- Schema version 3 (migrated from 2, with a faithful v1 migration test): ordered reply steps (text, emoji, sticker by file_id), owner settings (timezone, language, owner name), reply exceptions, status soft delete, reply mode, minimum interval, local hour window, and a `partial` delivery state with `parts_sent`.
- Replies quote the incoming message by default (`reply_parameters`); `plain` mode sends without quoting.
- A status can send several parts in order. A part that fails after earlier parts were delivered makes the reply `partial`: final, never resent.
- Placeholders `{name}`, `{time}`, `{date}` and `{owner}`; the contact's name is used only for that reply and never stored.
- Policy gates run before a reservation: inactive status, exception contact, outside the hour window, minimum interval.

### Logging
- Structured logs with a correlation ID per Telegram update, a bot scope and the stage that failed (`docs/LOGGING.md`).
- Separate `master.log` and `tenants/bot-<id>.log` files. A child bot's records never reach another child's file or the master file.
- Redaction of bot tokens, `password`/`secret`/`token`/`api_key` values, PEM and Fernet keys and bearer tokens, in messages, arguments and tracebacks.
- Identical repeated WARNING/ERROR lines are collapsed within a window, with a count.
- Size-based rotation with bounded history for every file.
- `/logs` for child owners (own bot) and platform admins (`/logs` and `/logs <BOT_ID>`).
- CRITICAL records are sent to platform admins, rate limited.
- `ziko logs --master`, `--bot <BOT_ID>` and `--level` for the log files.
- `update.sh` now starts with an `UPDATE_START` stage.

### Fixed
- Platform backup: the encrypted platform archive now contains the plain, integrity-checked SQLite snapshot. Previously it stored the age-encrypted file, so `restore-platform.sh` always refused to restore it.
- Updater: the plaintext pre-update database snapshot is removed on every exit path, including failures.
- Owner `/health` and statistics: the statistics screen now uses the keys that `get_statistics()` returns (it previously always showed "not available").
- User-visible messages (`/health`, token-revoked admin notice, CLI access denial, installer errors) no longer show a literal `\n`.
- Child-bot supervisor: the restart backoff resets after a poller stays up for 60 seconds, instead of staying at its maximum forever.
- Managed bot credential updates: if the update is refused or fails, the previous poller is restarted instead of leaving the bot stopped.
- Managed bot creation by platform admins honours the multi-bot allowance, as the token-connect path already did.
- Updater reads CRLF-terminated `release.conf` correctly.
- Updater: stage-by-stage logging, dry-run of migrations on copies before any live change, verified backup (archive and DB snapshot), installed-tree verification, and a post-update health check (integrity, schema version, token decryption, optional getMe). Failures roll back, including the service restart.
- Platform backups include a manifest with SHA-256 for every file; restore refuses archives that do not match it.
- New `scripts/verify_platform.py` (manifest and health checks) and `scripts/migrate_check.py` (migration dry-run).

### Quality
- Resolved the five non-blocking Ruff findings.
- Added `tests/test_phase1_regressions.py`, including an end-to-end platform backup and restore test with real `age` and `sqlite3`.
- Added `tests/test_platform_manifest.py` (tampered, unlisted and missing-manifest detection).
- Added `docs/UPDATE_AND_BACKUP.md`: update stages, rollback, backup, restore and health checks.

### Known open items (not in 1.4.1)
- Full systemd, Telegram and Business behaviour still needs a live run on the server (see docs/reports/1.4.1-phase1-fixes.md).
- GitHub Actions `actions/checkout` and `actions/setup-python` are still SHA-pinned to versions that run on Node.js 20. Replace them with SHAs of Node.js 24 releases, verified with `gh api`, then run CI.

## [1.4.0] - 2026-11-25

### Bot engine improvements
- Added privacy-preserving per-bot delivery statistics (sent, failed, uncertain, pending, inbound events, active Business connections).
- Added owner-only `/health` command to each tenant bot to diagnose Business connection rights and auto-reply state.
- Hardened inbound Business message validation against incomplete update objects.
- Kept each tenant's database, FSM, owner allow-list and Business connection isolated.

### Existing behavior retained
- Telegram Business connection updates are persisted per tenant bot.
- Replies are sent only when the connection is enabled and `can_reply` is explicitly granted.
- Private incoming customer messages are deduplicated and use the selected status reply.
- At-most-once delivery protection remains in place to avoid duplicate replies after ambiguous network failures.

### Validation
- Static compilation and shell syntax checks are required for this archive.
- Telegram Business linking and live multi-tenant behavior must be verified on a real Telegram Business account before production rollout.

## [1.3.0] - 2026-11-25

### Fixed
- Added an explicit tenant-supervisor shutdown state so child pollers cannot restart while the service is stopping.
- Disabled signal-handler installation in child dispatchers; the master dispatcher remains the process signal owner.
- Added bounded graceful cancellation and cleanup for child pollers.
- Added a credential-rotation path that stops the old poller before replacing a managed-bot token, avoiding an Unauthorized/disable race.
- Stale Telegram callback queries are now treated as expired UI interactions instead of handler failures.

### Improved
- Prune old inbound update identifiers at startup (30 days by default; configurable with `ZIKO_EVENT_RETENTION_DAYS`, 1..365).
- Set an explicit systemd stop timeout aligned with child-poller cleanup.
- Added lifecycle and operational notes for the 1.3.0 release.

### Validation
- Static compilation and shell syntax checks are performed for this archive; live Telegram and systemd behavior still require server-side verification.

# Changelog

## [1.2.2] - 2026-11-25

### Fixed
- Made the root `VERSION` file the single source of truth for the application version.
- Derived Python package metadata from `VERSION` and centralized CI/release validation.
- Release archives now preserve and verify their embedded version instead of rewriting it from the tag.
- Installer and updater reject mismatched or missing version markers.

## [Unreleased]
### Added
- Best-effort sync of the master bot's profile photo to child bots (optional `ZIKO_TENANT_PROFILE_PHOTO` fallback). Not tested against live Telegram.

## [1.2.1] - 2026-11-24
### Fixed
- Increased the default concurrent child-bot polling limit to match the default tenant capacity (50).
- Exposed running, waiting, starting, and stopped child-bot states in the platform `/tenants` command.
- Added queue and slot-acquisition logs so enabled bots waiting for capacity are no longer invisible.
- Added regression tests for poller queue visibility and the default capacity.

All notable changes to ZIKO are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
[Semantic Versioning](https://semver.org/).

## [1.2.0] - Unreleased

### Security and supply-chain hardening
- Require age-encrypted full-platform backups; remove plaintext staging archives after encryption.
- Verify backup ciphertext SHA256 before restore and decrypt with an operator-managed age identity.
- Reject legacy plaintext platform archives by default; require an explicit compatibility override.
- Verify GitHub build provenance during GitHub installation and stable-channel updates.
- Generate SLSA build-provenance attestations for release archives.
- Add `pip-audit` to CI and release verification.
- Add weekly Dependabot updates for Python dependencies and GitHub Actions.
- Pin GitHub Actions used by CI and release workflows to immutable commit SHAs.

### Tenant reliability and capacity
- Disable child bots automatically when Telegram returns Unauthorized for their token.
- Notify platform administrators when a child bot is disabled because its token was rejected.
- Bound concurrently active child-bot pollers with `ZIKO_TENANT_MAX_CONCURRENT_POLLERS` (default 10).

### Backup, restore and service hardening
- Add systemd kernel, device, address-family and syscall restrictions.
- Add systemd restart burst limits.
- Add shell-level backup, restore and rollback contract tests.

### Documentation and repository hygiene
- Update Persian and English READMEs for repository ownership and current release status.
- Move historical QA, merge and integration reports under `docs/reports/`.
- Move preserved original module snapshots under `docs/archive/`.
- Remove the embedded BOM and reorder changelog entries.

## [1.1.0] - 2026-11-24

- Fix Telegram Managed Bot update registration by registering the `managed_bot` filter on the root `Dispatcher.update` observer.
- Preserve secure managed-bot token retrieval, encrypted registry updates and tenant startup.
- Add nested terminal navigation for Bot Management, Tenant Management, Auto Reply, Telegram Business, Backup & Restore, and Logs.
- Add log actions for the last 50 lines, live follow and validated custom line counts.
- Improve terminal rendering on narrow, ASCII-only and no-colour consoles.
- Add CLI diagnostics, version handling, tenant management and full-platform backup/restore support.
- Add managed child-bot creation, encrypted token registry, per-tenant SQLite databases and independent polling runtimes.
- Add master commands to list, disable and re-enable child bots.
- Preserve configuration and data during updates, with health checks and automatic rollback.
- Add CI and release workflows for Python 3.12, pytest, Ruff, shell checks and release archives.

## [1.0.9] - Maintenance revision included in 1.1.0

- Require root at the beginning of the installer and for every ZIKO CLI invocation.
- Add explicit root-only access guidance and post-install instructions.
- Make dashboard and child-bot registry inspection resilient to filesystem permission errors.
- Add live host CPU, memory, disk, load and uptime metrics plus main-process CPU/RAM estimates.
- Expand diagnostics with Telegram `getMe`, webhook/polling mode, polling-conflict log checks and optional confirmed test delivery.

## [1.0.8] - Managed Bots onboarding

- Add Telegram Managed Bots onboarding through the official Telegram confirmation flow.
- Retrieve managed bot tokens through `getManagedBotToken` without asking customers to copy them.
- Encrypt refreshed credentials when Telegram reports a managed-bot token update.
- Preserve private-token connection as a fallback.
- Add `managed_bot` to polling updates and the `/connect_bot` command.
