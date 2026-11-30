# SECURITY — ZIKO Personal Assistant

Scope: the Telegram Connected Business Bot auto-reply assistant described in the shared
engineering specification (Python 3.12, aiogram 3.x, SQLite/aiosqlite, long polling, Ubuntu 24.04
on a single EC2 host).

This document states the security **requirements and controls the project must satisfy**. It is
not evidence that they are satisfied. Evidence is the executed test run recorded in
`QA_REPORT_TEMPLATE.md`; anything not covered by an executed test is listed under
"Manual verification".

## 1. Assets and trust boundaries

| Asset | Why it matters | Where it lives |
|---|---|---|
| Bot token | Full control of the bot | `.env` (production), process memory |
| Admin ID list | Defines who can control auto-replies | `ADMIN_IDS` in `.env` |
| Business connection (id, owner id, rights) | Allows sending as the owner's account | SQLite |
| Delivery metadata (ids, timestamps, error class) | Prevents duplicate replies | SQLite |
| Contacts' message content | Private third-party data | **Must never be stored or logged** |

Trust boundaries: Telegram Bot API (long polling, outbound HTTPS only) ↔ application ↔ local
SQLite file. There is no inbound application interface.

## 2. Hard rules (from the spec)

1. No Telethon, Pyrogram, MTProto or userbot login; no phone number, login code, password,
   2FA password, `api_id` or `api_hash`; no stored personal-account sessions.
2. Official Bot API only; connection permissions (`is_enabled`, `rights.can_reply`) are honoured
   and never bypassed.
3. Only numeric IDs in `ADMIN_IDS` may use the management interface.
4. Default state is OFF; nothing is sent until an admin activates a status.
5. Only message IDs and delivery metadata are persisted; no message bodies.
6. Bot tokens, message bodies and full connection details are never logged.

## 3. Threats and required controls

| # | Threat | Required control | Automated check |
|---|---|---|---|
| T1 | Non-admin operates the panel (commands or callbacks) | Admin check on every message and callback; no inline controls shown to non-admins | `test_admin_security.py` (unauthorized tests) |
| T2 | Forged or stale callback data / FSM state used by a non-admin | Re-validate admin identity on **every** FSM step, not only on entry | `test_non_admin_cannot_complete_edit_flow_via_forged_fsm_state` |
| T3 | Oversized or empty reply texts | Reject empty/whitespace-only text and anything above the limit (Telegram max 4096 chars) | `test_empty_or_excessively_long_text_is_rejected` |
| T4 | Duplicate or concurrent replies to one contact | Atomic `claim_reply` returning a `claim_token` or `None` per `(connection_id, chat_id, session_id)`; dedup of inbound events | `test_storage.py` concurrency + dedup tests; `test_business_handler.py` concurrent handlers |
| T4a | Stale worker completes or releases another worker's reservation | `complete_reply` / `release_reply` accept only the current holder's `claim_token`; stale, forged, wrong-chat and wrong-session tokens change nothing | `test_stale_*`, `test_token_is_bound_to_its_own_chat_and_session`, `test_unknown_token_*`, `test_concurrent_stale_completions_*` |
| T4b | Duplicate message after an ambiguous Telegram outcome or a crash | Ambiguous outcomes are recorded as `DeliveryOutcome.UNCERTAIN` and never retried in the same session; the production default `expired_lease_policy` is `"uncertain"`, so an expired un-completed reservation is not re-granted | `test_uncertain_*`, `test_expired_lease_*`, engine `test_ambiguous_network_outcome_*` |
| T4c | Leaked reservation (claim taken, Telegram never contacted, slot stuck) | `release_reply(claim_token)` when sending has not started; every granted token is settled exactly once | `test_release_*`, `test_failure_before_sending_releases_the_claim_and_allows_retry`, `assert_every_claim_settled_once` |
| T4d | Legacy `sent=True/False` API reintroduced | Removed from `Database`; no call sites in production code | `test_legacy_sent_flag_api_is_gone`, `test_production_code_does_not_use_legacy_sent_flag_api`, `test_every_complete_reply_call_in_production_passes_claim_token_and_outcome` |
| T5 | Replying when not allowed (OFF, disabled connection, no `can_reply`) | Gate every reply on global switch, connection `is_enabled` and `can_reply` | `test_business_handler.py` gate tests |
| T6 | Replying to the wrong audience (groups, channels, bots, owner, admin chat, edits) | Filter before claiming any slot | `test_business_handler.py` ignore tests |
| T7 | Secret disclosure through logs, errors or `repr()` | Redaction filter; never format raw exceptions that may contain request URLs; `Settings` repr must not expose the token | `test_failure_details_do_not_leak_token_or_body`, `test_settings_repr_does_not_leak_bot_token` |
| T8 | Private content retained at rest | No content columns; store only ids, timestamps, status, error class | `test_schema_has_no_message_content_columns`, `test_private_message_body_is_never_persisted` |
| T9 | SQLite file readable by other local users | DB file and directory created with owner-only permissions (0600 / 0700) | `test_database_file_is_not_group_or_world_accessible` |
| T10 | Secrets committed to Git | `.env` and SQLite files in `.gitignore`; `.env.example` holds placeholders only | `test_env_file_is_excluded_from_git`, `test_sqlite_files_are_excluded_from_git`, `test_no_real_secret_committed_in_env_example` |
| T11 | Personal-account takeover paths | No MTProto/userbot libraries or login material anywhere in source or dependencies | `test_no_mtproto_or_userbot_imports`, `test_no_personal_account_login_material_in_source`, `test_dependency_files_do_not_list_mtproto_clients` |
| T12 | Inbound attack surface | Long polling only; no webhook, no listening socket | `test_no_inbound_web_server_or_webhook`, `test_polling_is_the_update_mechanism` |
| T13 | Telegram rate limits (FloodWait / RetryAfter) and API errors causing loops or duplicate sends | Confirmed API rejections (`TelegramBadRequest`, `TelegramForbiddenError`, `TelegramRetryAfter`) are recorded as `REJECTED` so a later message may retry; network timeouts/resets and unknown errors are `UNCERTAIN`; never retry concurrently. **v1.6.2, opt-in (`ZIKO_RATE_LIMIT_AUTO_RETRY=1`, off by default):** a `TelegramRetryAfter` additionally schedules ONE bounded automatic retry after Telegram's own cooldown (capped by `ZIKO_RATE_LIMIT_MAX_RETRY_SECONDS`, default 30s), so the contact does not have to send a second message. The claim is still never held while sleeping (unchanged from the rule below); the retry is a brand-new `claim_reply` attempt, so every existing gate (live session, enabled connection, schedule, at-most-once) applies to it unchanged. Never retried after a partial send. | `test_confirmed_api_rejection_*`, `test_ambiguous_network_outcome_*`, `test_unexpected_exception_during_send_is_treated_as_uncertain`, `test_rejected_is_never_used_for_ambiguous_errors`, `tests/test_rate_limit_retry.py` (opt-in path; default-off path re-verified in the same file) |
| T14 | Missing business updates because `allowed_updates` omits them | Request `business_connection` and `business_message` explicitly | `test_business_updates_are_requested_from_telegram` (source reference check only) |


## 3a. Optional AI reply engine: a new trust boundary (v1.7, opt-in)

Every control above assumes the trust boundary documented in section 1: Telegram Bot API
in, local SQLite, nothing else. **The optional AI reply engine changes that boundary**: when
an owner explicitly enables it and sets an API key, the customer's message text is sent
over HTTPS to a third-party provider (Anthropic, OpenAI or Google) to generate the reply.
This is the first and only place in ZIKO where private message content leaves the local
machine. Treat it accordingly:

| # | Threat | Required control | Automated check |
|---|---|---|---|
| T15 | AI subsystem active for an owner who never asked for it | Off by default (`ai_settings.enabled = 0`); cannot be turned on without an API key already stored (`set_ai_enabled` rejects it); each bot's switch is independent | `test_enable_without_a_key_is_rejected`, `test_disabled_returns_none_with_no_network_call` |
| T16 | Customer message content persisted at rest once AI is involved | No column in `ai_settings`/`ai_usage` can hold message content (`system_prompt` is owner-authored configuration, not customer text); the provider call holds the text only in memory for one request | `test_no_column_can_hold_message_content` (tests/test_ai_storage.py), `test_ai_generated_reply_never_persists_the_customer_message_body` |
| T17 | Customer message content or the provider's reply logged | Provider errors surface only the exception type and HTTP status, never the request or response body; the engine's own log lines never include message text | `test_ai_generated_reply_is_never_logged` |
| T18 | Provider API key exposure (storage, logs, admin UI) | Encrypted at rest with a dedicated Fernet key (`app/ai_key.py`, same rotation-safe `MultiFernet` pattern as child-bot tokens); the admin's message containing the raw key is deleted from the chat immediately after it is read; the key is never echoed in any panel screen or log line | `test_setting_a_key_encrypts_it_and_never_echoes_it_back`, `test_stored_api_key_is_never_logged` |
| T19 | AI reply used despite a low-quality/refused/truncated generation | A HEURISTIC confidence score (see app/ai/providers.py -- none of the three providers return a real one) gates every reply against an owner-configured threshold; below it, or on any provider/network failure, the engine returns `None` and the existing rule-based reply is used unchanged | `test_below_confidence_threshold_falls_back_but_usage_still_recorded`, `test_provider_error_returns_none_and_records_a_failure` |
| T20 | AI-generated text treated as instructions or used to perform an action | The provider's response is used ONLY as the literal text of one outbound message; it is never evaluated, never used to call another API, and never granted any administrative capability | (architectural: no execution path exists for this; verified by code review) |

**What this does NOT claim:** the heuristic confidence score in T19 is not a safety filter
against a provider producing an inappropriate reply to an unusual customer message --- it
only detects an empty/refused/truncated generation. An owner enabling AI replies is relying
on the chosen provider's own safety behaviour for content quality; review the provider's
own policies before enabling this in a live business account.


## 3b. Basic CRM: owner-authored contact notes and segments (v1.8-v1.9, no new trust boundary)

Unlike the AI reply engine (section 3a), this feature introduces no new trust boundary:
nothing leaves the local machine, and nothing is derived from a contact's own messages.
v1.9 adds one deliberate, documented behavioural effect (the VIP exemption below); the
original v1.8 claim that "the business engine never reads the contacts table" no longer
holds for the segment lookup specifically -- label/note remain purely informational.

| # | Threat | Required control | Automated check |
|---|---|---|---|
| T21 | A contact's own message content ends up in their CRM note/label | Every write path (`set_contact_label`, `set_contact_note`) is driven only by the owner's own admin-panel text input (`app/handlers/contacts_panel.py`); the business message handler (`app/services/auto_reply.py`) never calls, imports, or references label/note | `test_no_column_can_hold_message_content` (tests/test_contacts_storage.py) |
| T22 | A contact note/label silently changes who gets an auto-reply or what it says | Label and note are never read by the business message engine; only the **segment** value does, and only for the one documented effect below | (architectural: no label/note call site exists; verified by code review) |
| T22a | A segment's behavioural effect is undocumented, unbounded, or costs every message a database query even when unused | The ONLY behavioural effects of any segment, all for `vip` (`app/services/auto_reply.py`): exemption from a status's minimum reply interval, from the status's own hour window, and from the typing pause. `blocked` reuses the pre-existing `reply_exceptions` gate unchanged. `normal` changes nothing. The segment lookup is lazy and cached once per message -- it runs at most once, only when one of the three gates would otherwise have refused/delayed the reply; a bot using none of those settings pays zero extra queries. A failed lookup fails SAFE (every gate enforced), never open | `tests/test_contact_segment_behavior.py` (all three exemptions, non-VIP contacts unaffected by each, reverting VIP restores every gate, a blocked contact never reaches any of them, zero/one lookups verified by call-counting, fail-safe on a broken lookup) |
| T23 | Re-adding an existing contact silently erases a note or label already recorded | `set_contact_label`/`set_contact_note` each update only their own column; the add flow checks for an existing row first | `test_updating_label_does_not_erase_an_existing_note`, `test_re_adding_an_existing_contact_never_wipes_its_label` |
| T23a | "Blocked" and "vip" become two inconsistent, independently-managed mechanisms (the opposite of the intended unification) | `set_contact_segment` is the single API; choosing "blocked" drives the **pre-existing** `reply_exceptions` table (no second blocking table) and resets any stored "vip" flag; `add_reply_exception` itself (shared by the OLDER "🚫 استثناهای پاسخ" panel) also resets a stale "vip" flag, so blocking/unblocking through EITHER panel can never silently resurrect a stale VIP status | `test_blocked_is_the_existing_reply_exceptions_mechanism`, `test_legacy_block_unblock_cycle_never_resurrects_a_stale_vip_flag` (tests/test_contacts_storage.py) |
| T24 | Non-owner reads or edits contact notes/segments | Same router-level `AdminFilter` as every other admin panel; FSM text-input handler and the segment buttons are also behind it; a forged `chat_id\|segment` callback value is validated before any write | `test_non_admin_cannot_reach_the_contacts_panel`, `test_forged_chat_id_on_view_is_refused` |

## 4. Deployment hardening (manual verification)

These cannot be proven by unit tests and must be checked on the server and recorded in the QA report.

**Network**
- EC2 security group: no inbound rules except SSH (port 22) restricted to known admin IP ranges.
  The application needs outbound HTTPS to `api.telegram.org` only.
- Confirm with `ss -tlnp` that the service process listens on nothing.

**Host and process**
- Run as a dedicated unprivileged user (e.g. `ziko`), not root.
- `/opt/ziko-assistant` owned by that user; `.env` mode `0600`; data directory `0700`;
  DB file `0600` (set `umask 077` in the service unit or chmod after creation).
- systemd hardening suggestions: `NoNewPrivileges=yes`, `ProtectSystem=strict`,
  `ReadWritePaths=/opt/ziko-assistant/data`, `PrivateTmp=yes`, `ProtectHome=yes`,
  `Restart=on-failure`.
- Keep Ubuntu security updates enabled (`unattended-upgrades`); restrict SSH to key auth.

**Secrets**
- Generate the token in BotFather; rotate immediately (`/revoke`) if it appears in any log,
  ticket, chat or repository history.
- Never paste the token or `.env` into issue trackers or the QA report.
- Backups of the SQLite file contain connection metadata: encrypt and restrict them.

**Telegram configuration**
- Business Mode enabled in BotFather; the owner grants only the permissions required
  (reply to messages). The bot must still verify `can_reply` itself.
- Verify the owner connection with the official Chat Automation flow only. Never request the
  owner's phone number, codes or passwords.

**Logging**
- Log level INFO in production. Journald retention should be bounded.
- Review a sample of production logs for tokens, URLs containing `/bot<token>/`, and message text.

## 5. Known limits of the automated tests

- The authoritative `docs/specs/MODULE1_CONTRACT.md` is included in this project. Its signatures and semantics are implemented by `app.storage.Database`; assumptions A10-A14 in the QA fixture were reconciled against that contract.

- Tests mock Telegram; they cannot prove behaviour against the live Bot API (for example the
  exact shape of `business_connection` rights in a given Bot API release). Verify the integration
  against the current official documentation and a real connected test account before go-live.
- Static checks use pattern matching and can miss obfuscated code; they complement code review.
- File-permission checks reflect the test machine's umask and filesystem; confirm on the server.
- Concurrency tests exercise one event loop (plus a second DB handle); they do not simulate two
  separate OS processes.

## 6. Reporting and incident response

1. Suspected token leak: revoke in BotFather, update `.env`, restart the service, review logs and
   Git history, and record the incident.
2. Unexpected replies sent: disable auto-reply from the admin panel (or stop the service), then
   inspect delivery metadata by connection id, chat id and session id.
3. Suspected unauthorized admin access: verify `ADMIN_IDS`, rotate the token, review logs.


## AI provider API keys

If any bot's owner enables the AI reply engine, its provider API key is encrypted at rest
with a dedicated Fernet key, `ai-provider.key`, generated on first use beside the configured
database directory (mode `0600`), or at `ZIKO_AI_KEY_FILE` if set (same external-key pattern
as `ZIKO_TENANT_KEY_FILE`). It is a SEPARATE key from `tenant-token.key`: losing it only
makes stored AI provider keys unrecoverable (the owner re-enters them), it does not affect
child-bot Telegram tokens or vice versa.

`scripts/backup.sh` / `scripts/restore-platform.sh` handle it the same way they already
handle `tenant-token.key`: an internal key rides along inside the encrypted platform
archive; an external key (`ZIKO_AI_KEY_FILE` set) is EXCLUDED from every platform backup and
only its SHA-256 fingerprint is recorded in the manifest, so restore can detect a mismatch.
Keep an offline copy of an external AI key yourself -- without it, every bot's stored AI
provider API key becomes unrecoverable after a restore.

## Child bot tokens and tenant isolation

Child bo

Each child bot has a separate SQLite database file and its own admin allow-list containing only the registering Telegram user ID. The master bot stores only tenant metadata and encrypted child bot tokens. The current multi-bot runtime uses one long-polling task per child bot in one service process; it is an initial single-server design, not a claim of unlimited scale or multi-host failover.


## Backup encryption

Version 1.2.0 encrypts both standalone database backups and complete platform archives with age before publication.
Configure `ZIKO_AGE_RECIPIENT` on backup/update invocations and store the
matching private identity separately from the backup destination. Never put
the age identity in the backup archive, source repository, or same storage
account as the encrypted archive. The SHA256 sidecar detects accidental
corruption; age recipient encryption protects confidentiality.

The restore identity must be root-owned with mode `0400` or `0600`; the default path is `/etc/ziko-assistant/backup-age-identity`.
