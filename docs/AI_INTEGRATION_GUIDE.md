# AI Integration Guide

Scope: the optional AI reply engine added in v1.7 (`app/ai/`, `app/ai_key.py`,
`app/handlers/ai_panel.py`). Off by default; nothing in this document changes behaviour
for an owner who never opens the "🤖 هوش مصنوعی" panel.

## What it does

When an owner enables it and provides an API key, an incoming Business message that would
otherwise receive the configured status reply is instead answered by a chat-completion
call to the chosen provider (Anthropic Claude, OpenAI, or Google Gemini). The AI's reply
text becomes the message sent to the contact, through the exact same send path (typing
pause, at-most-once delivery, reply-quoting) as every other reply.

**It never replaces the status/rotation reply by default**, and it is never used at all
unless the owner has:
1. Set a provider API key (encrypted before storage).
2. Explicitly turned the engine on (the toggle is refused without a key already set).

If AI is enabled but a particular attempt fails for any reason -- disabled mid-session,
decryption failure, provider timeout, HTTP error, or a generated reply that looks like a
refusal or was cut off -- the engine returns nothing, and the existing rule-based reply
(status text, or the active rotation variant) is sent instead, exactly as it would have
been in any earlier release. See `app/ai/engine.py::AIReplyEngine.maybe_generate`.

## Privacy: what changes and what does not

Before this feature, ZIKO's privacy guarantee was absolute: no customer message content
ever left the local machine or was ever written to disk (see `SECURITY.md` section 1 and
the `database_schema.sql` header comment). **Enabling AI for a bot changes this**: the
customer's message text is sent over HTTPS to the chosen provider to generate a reply.

What is unchanged:
- The message text is **never written to any database table**. `ai_settings` stores only
  the owner's configuration (provider, encrypted key, threshold, system prompt); no column
  anywhere holds per-message customer content. See
  `tests/test_ai_storage.py::test_no_column_can_hold_message_content`.
- The message text is **never logged**, by this module or any other.
- There is **no conversation memory**: each provider call sees only the current message,
  not any history. Introducing persistent AI memory would need to be a separate, clearly
  labeled, explicitly opt-in, encrypted, retention-limited feature -- it does not exist
  today and was deliberately kept out of scope for this change.

What an owner should know before enabling this:
- The provider (Anthropic, OpenAI or Google) will process the customer's message text
  under *that provider's own* data-handling and retention policies. Read them before
  enabling this for a live business account.
- There is no way for ZIKO to guarantee what a third-party API does with the text once it
  leaves this process; the local guarantees above are the only ones ZIKO itself controls.

## The confidence threshold is a heuristic, not a provider score

None of Anthropic's, OpenAI's or Google's chat-completion APIs return a calibrated
confidence score for a generated answer. `app/ai/providers.py::_heuristic_confidence`
computes a 0.0 / 0.5 / 1.0 proxy from the response shape alone:

| Heuristic value | Meaning |
|---|---|
| 0.0 | Empty response, or text matching a refusal pattern ("I cannot...", "نمی‌توانم...") |
| 0.5 | Non-empty, but the provider reports it was cut off before finishing (ran out of tokens) |
| 1.0 | Non-empty and the provider reports it finished normally |

The confidence threshold (owner-configurable, three presets: 0.3 / 0.6 / 0.85) gates
against this heuristic. It is useful for catching obvious failures (refusals, truncation,
empty output) -- it is **not** a quality or safety filter on the content of a normal reply.
Do not present it to an owner as "the AI's confidence in its answer"; it measures whether
the generation completed cleanly, nothing more.

## Providers

Implemented behind one interface (`app.ai.providers.AIProvider`): Anthropic Claude
(`AnthropicProvider`), OpenAI (`OpenAIProvider`), Google Gemini (`GeminiProvider`). Each is
a direct HTTPS client (via `aiohttp`, no provider SDK) with an explicit timeout and at most
one retry, only for a transient failure (timeout, connection error, HTTP 5xx); an HTTP 4xx
(bad key, bad request, rate limited) is never retried automatically.

**Endpoint URLs and model names were current when this was written and were NOT verified
against a live account in this environment** (no network access during development; see
Verification status below). Before production use:
- Confirm the endpoint URL, request/response shape and default model name against the
  provider's current official documentation (each provider docstring in
  `app/ai/providers.py` names the exact endpoint assumed).
- Run `ziko` (or the admin panel's "🧪 تست اتصال" / test-connection button) against a real
  account to confirm the configured model actually responds.

## Configuration (admin panel)

Each bot (master or child) has its own independent AI settings, reached from its own admin
panel: "🤖 هوش مصنوعی".

| Control | Effect |
|---|---|
| فعال‌سازی / غیرفعال‌سازی | On/off. Refused to turn on without a key already stored. |
| ارائه‌دهنده | anthropic / openai / gemini |
| ثبت/تغییر کلید API | Paste the key in a private message; it is encrypted immediately, and the message that carried it is deleted from the chat. The raw key is never shown again anywhere. |
| حذف کلید | Removes the stored key and turns the engine off. |
| آستانه اطمینان | 0.3 (permissive) / 0.6 (balanced) / 0.85 (strict) -- see the heuristic note above. |
| دستورالعمل سیستمی | Free-text instruction for how the AI should write (tone, things to avoid). Up to 2000 characters. Empty uses a built-in default. |
| تست اتصال | Calls the provider live with a trivial fixed prompt, using the currently stored settings, bypassing both the enabled flag and the confidence threshold -- it answers "does the key/model work", not "would this specific reply have been used". |

## Key management

The API key is encrypted with a dedicated Fernet key, separate from the child-bot token
key (`tenant-token.key`): `ai-provider.key`, generated on first use next to the configured
database directory (mode `0600`), or at `ZIKO_AI_KEY_FILE` if set (same external-key
pattern as `ZIKO_TENANT_KEY_FILE`; see `app/key_location.py` and `.env.example`). All bots
on one installation (the master bot and every child bot) share this one key -- only the
encryption key is shared; each bot's own encrypted API key is stored separately in its own
database. This mirrors how one `tenant-token.key` already encrypts every child bot's
Telegram token (see `SECURITY.md`, "Child bot tokens and tenant isolation").

**Backup and restore**: `scripts/backup.sh` includes `ai-provider.key` in the platform
archive when it is kept locally (the default); when `ZIKO_AI_KEY_FILE` points outside the
data directory, the key is excluded from the archive and only its SHA-256 fingerprint is
recorded in `manifest.json` (same pattern as `tenant-token.key`). `scripts/restore-platform.sh`
restores it the same way it restores `tenant-token.key` -- swapped with a pre-restore
backup kept for rollback, and never touched at all if the key is external on this server.
Restore validates the key file's own format (every line parses as a Fernet key) and refuses
an archive that claims an external key but also contains the file; it does NOT decrypt every
bot's stored AI provider API key during restore (that would need per-database Fernet
decryption across every extracted database, not implemented -- see the limitation below).

`app/key_rotation.py`'s rotation procedure was written for `tenant-token.key`; it was NOT
extended to `ai-provider.key` in this change (see Known limitations below). Rotate the AI
key manually for now: generate a fresh key, keep the old one on the same file (newest line
first, same format `app/ai_key.py` reads), decrypt and re-encrypt every bot's stored API
key with the new key, then remove the old line -- or simply have every owner re-enter their
key after generating a fresh key file.

## Usage accounting

`ai_usage` (per bot) accumulates `total_calls`, `total_tokens`, `total_failures` and
`last_called_at`. This is aggregate counting only -- no per-message record, no message
content, ever. It is shown at the top of the AI panel. There is no cost estimate in money:
provider pricing changes independently of this code and was out of scope to hardcode.

## Interaction with the rate-limit auto-retry feature (v1.6.2)

If both the AI engine and `ZIKO_RATE_LIMIT_AUTO_RETRY=1` are enabled for the same bot, a
scheduled rate-limit retry (see `CHANGELOG.md` 1.6.2) never calls the AI provider again --
it falls back to the rule-based reply. This is deliberate: it keeps combining the two
opt-in features from silently doubling the AI provider cost for one customer message. See
`app/services/auto_reply.py::_claim_and_send`, the `retry_count == 0` guard.

## Verification status -- read before trusting this feature

This was developed in a sandboxed environment with **no network access** and without
`aiogram`, `aiosqlite` installed, but **`cryptography` and `aiohttp` happened to be
available**, which made genuine, executed verification possible for the parts that do not
need a live Telegram/SQLite stack:

**Actually executed and passing, with real assertions (not just syntax-checked):**
- `app/ai_key.py`: encryption/decryption round-trip, rejection of an empty value, rejection
  of a corrupted ciphertext (with no leak of the invalid input in the error), multi-key
  rotation (old ciphertext still decrypts after a new key is prepended), external-path
  resolution and its validation. NOT executed: the atomic key-file creation itself
  (`os.open` with `O_EXCL`) -- blocked by this specific sandbox tool, unrelated to a real
  deployment; verified by code review only (it mirrors the long-shipped pattern in
  `app/tenant_registry.py::_load_or_create_key`).
- `app/ai/providers.py`: all three providers' success path, the one-retry-on-5xx/timeout/
  connection-error policy, the never-retry-on-4xx policy, malformed-response handling, and
  the confidence heuristic for every case (clean finish, truncated, empty, English refusal,
  Persian refusal) -- all executed against a mocked HTTP layer (`aiohttp.ClientSession`
  monkeypatched; no real network).
- `app/ai/engine.py`: every fallback path in `maybe_generate` (disabled, no key, empty
  customer text, corrupted ciphertext, provider error, below-confidence-threshold,
  settings-read failure) and `test_connection` (bypassing the enabled flag), executed with
  a duck-typed fake database and the mocked HTTP layer above.

**Written, reviewed, syntax-checked, but NOT executed** (this sandbox has no `aiogram` or
`aiosqlite`):
- `tests/test_ai_storage.py`, `tests/test_ai_panel.py`, `tests/test_ai_privacy.py`'s
  integration-level assertions (the pure crypto/HTTP-mocking parts of the privacy test
  were logically verified the same way as the engine tests above, but the file as a whole
  needs `aiogram`/`aiosqlite` to run).
- The admin panel UI itself (`app/handlers/ai_panel.py`) end to end.
- Live calls to a real Anthropic/OpenAI/Gemini account (no network in this environment, no
  API keys provided).
- `scripts/backup.sh` / `scripts/restore-platform.sh` now handle `ai-provider.key` the same
  way they already handle `tenant-token.key` (v1.7.1, see CHANGELOG): included in the
  platform archive when kept locally; excluded (fingerprint-only) when `ZIKO_AI_KEY_FILE`
  points outside the data directory; the archive's manifest validation
  (`scripts/verify_platform.py::verify_manifest`) was extended and genuinely re-executed
  against real test cases (see Verification status below) to confirm it.

Before relying on this feature in production, run:
```bash
python -m pip install -r requirements-dev.txt
python -m compileall -q app scripts tests
python -m pytest -q -ra tests/test_ai_key.py tests/test_ai_providers.py tests/test_ai_engine.py \
                        tests/test_ai_storage.py tests/test_ai_privacy.py tests/test_ai_panel.py
python -m pytest -q -ra          # full suite -- confirm zero new failures/errors
```
and test the "🧪 تست اتصال" button against a real provider account before telling any owner
to turn the feature on.
