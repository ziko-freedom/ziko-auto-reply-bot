# IMPLEMENTATION_REPORT.md — Optional AI Reply Engine (v1.7.0)

## Scope
The largest real gap identified in the initial manual audit of ZIKO v1.6.1: no AI
integration existed at all (master brief section 4 — provider-independent AI engine,
confidence thresholds, fallback to rule-based replies, per-tenant enable/disable, usage
tracking). This report covers the design, what was implemented, what was genuinely
verified versus only reviewed, and what remains a known gap.

## User decisions this was built against
- All three providers (Anthropic Claude, OpenAI, Google Gemini) behind one interface from
  the start, not just one.
- The API key is entered through the admin panel and stored encrypted in the database, not
  via an environment variable.

## Architecture

```
app/ai_key.py           Dedicated Fernet key for AI provider API keys (separate from the
                         child-bot token key), same rotation-safe MultiFernet pattern as
                         app/tenant_registry.py / app/key_rotation.py.
app/ai/providers.py      AIProvider interface + AnthropicProvider / OpenAIProvider /
                         GeminiProvider. Direct HTTPS via aiohttp (no provider SDK). One
                         retry only on a transient failure (timeout/connection/5xx); never
                         on a 4xx. A HEURISTIC confidence score (0.0/0.5/1.0), since none
                         of the three APIs return a real one.
app/ai/engine.py         AIReplyEngine: per-bot orchestration. Reads ai_settings, decrypts
                         the key, calls the provider, gates on the confidence threshold,
                         records usage. EVERY failure mode returns None, meaning "use the
                         existing rule-based reply" -- disabled, no key, decrypt failure,
                         provider error, low confidence are all indistinguishable to the
                         caller by design (fail-safe, not fail-open).
app/handlers/ai_panel.py Admin UI: enable/disable, provider, API key entry (never echoed
                         back; the admin's message is deleted immediately), confidence
                         presets, system prompt, live "test connection".
app/storage.py           New additive tables ai_settings / ai_usage (one row per bot, no
                         schema version bump -- same pattern as reply_behaviour/brand_names
                         in v1.6, so a rollback to an earlier release is unaffected).
```

Integration point: `app/services/auto_reply.py::BusinessMessageEngine._claim_and_send`.
Right before the existing rotation-variant selection, if an `ai_engine` was given to the
constructor and this is not a scheduled rate-limit retry, the engine is asked for a reply;
if it returns one, it REPLACES the rotation/status steps entirely; otherwise the existing
logic (rotation, then status text) runs completely unchanged. Every other gate (global
switch, connection state, schedule, hour window, rate limiting, at-most-once claim) runs
exactly as before and applies identically whether the final reply came from AI or from the
rule-based engine -- the AI attempt sits inside the claim, not around it.

`AIReplyEngine` instances are constructed once per bot (the master bot in `app/main.py`,
and once per child bot via a single shared instance in `TenantBotManager`, matching how one
`tenant-token.key` already encrypts every child bot's Telegram token) and passed through
`create_business_router`/`create_admin_router`. Default is always `None` nowhere? No --
`ai_engine` is always constructed and always passed (unlike the v1.6.2 rate-limit feature,
which is an env-var opt-in); what stays off by default is each BOT's own `ai_settings.enabled`
flag, stored in its own database and set from its own admin panel. Constructing the engine
costs nothing extra until a message actually needs it (the encryption key is created lazily,
only on first real use).

## Files changed / added
- New: `app/ai_key.py`, `app/ai/__init__.py`, `app/ai/providers.py`, `app/ai/engine.py`,
  `app/handlers/ai_panel.py`.
- Edited: `app/models.py` (AISettings/AIUsage dataclasses), `app/storage.py` (ai_settings/
  ai_usage tables + 10 methods), `app/services/auto_reply.py` (ai_engine kwarg + the
  priority-over-rotation hook), `app/handlers/business.py` / `app/main.py` /
  `app/tenant_bots.py` (wiring), `app/handlers/admin.py` / `app/keyboards/admin.py` (menu
  button + panel registration, conditional on an engine being wired).
- Dependencies: `aiohttp` added explicitly to `requirements.txt` / `pyproject.toml` (was
  already pulled in transitively by aiogram; now imported directly).
- Docs: new `docs/AI_INTEGRATION_GUIDE.md`; `SECURITY.md` new section 3a (threats T15-T20)
  and an "AI provider API keys" backup/key-management note; `.env.example`
  (`ZIKO_AI_KEY_FILE`); one stale line fixed in `docs/MULTI_TENANT_MVP.md`; `CHANGELOG.md` /
  `VERSION` (1.7.0).
- Tests: `tests/test_ai_key.py`, `tests/test_ai_providers.py`, `tests/test_ai_engine.py`,
  `tests/test_ai_storage.py`, `tests/test_ai_privacy.py`, `tests/test_ai_panel.py`.

## Verification status — read before trusting this

This is the most important section. The build sandbox had no network access and did not
have `aiogram` or `aiosqlite` installed (same limitation this project's own `QA_REPORT.md`
already recorded for its own build sandbox) -- **but `cryptography` and, unexpectedly,
`aiohttp` were both available**, which made REAL, EXECUTED verification possible for a
meaningful slice of this feature, not just a syntax check.

**Genuinely executed, with real assertions, not fabricated:**
- `app/ai_key.py`: encrypt/decrypt round-trip, empty-value rejection, corrupted-ciphertext
  rejection with no leak of the bad input, multi-key rotation (old ciphertext still
  decrypts after a new key is prepended, same MultiFernet property `app/key_rotation.py`
  already relies on), external-path resolution and validation.
- `app/ai/providers.py`: all three providers' success path; one-retry on HTTP 5xx, on
  `TimeoutError`, and on `aiohttp.ClientConnectionError`; immediate, non-retried failure on
  HTTP 4xx; a malformed response shape raising a clean `AIProviderError` instead of a raw
  `KeyError`; the confidence heuristic for every documented case (clean finish, truncated,
  empty, English refusal phrase, Persian refusal phrase) -- all against a monkeypatched
  `aiohttp.ClientSession`, zero real network traffic.
- `app/ai/engine.py`: every branch of `maybe_generate` (disabled -> None with zero network
  calls; no key -> None; empty/whitespace customer text -> None without even reading
  settings; successful generation -> correct `AIReply` and usage recorded; provider error
  -> None and usage recorded as a failure; below-confidence-threshold -> None but usage
  still recorded as a success, since the API call itself succeeded; corrupted stored
  ciphertext -> None; a `db.get_ai_settings()` that raises -> None) and `test_connection`
  (bypassing the enabled flag, as designed) -- all with a duck-typed fake database (no
  aiosqlite needed) and the same mocked HTTP layer.
- One sandbox-specific restriction was hit and is NOT a real-deployment issue: this
  particular analysis environment unconditionally blocks the `os.open` syscall (even with
  write permissions granted), so `ai_key.load_or_create`'s atomic, `O_EXCL`-based key-file
  creation could not be executed here. Every other code path, including decrypt/encrypt of
  an already-created key, is exercised for real above. The blocked path is structurally
  identical to the already-shipped `app/tenant_registry.py::_load_or_create_key`.

**Written, reviewed, syntax-checked (`python -m compileall` clean across all 124 project
`.py` files), but NOT executed** -- needs `aiogram` and/or `aiosqlite`, neither installed
here:
- `tests/test_ai_storage.py` (the additive-table/setter/getter logic in `app/storage.py`).
- `tests/test_ai_panel.py` (the admin UI end to end).
- `tests/test_ai_privacy.py`'s full integration path through `BusinessMessageEngine` (its
  crypto/HTTP-mocking logic was verified the same way as the engine tests above, but the
  file as a whole needs the real stack to run).
- A live call to a real Anthropic, OpenAI or Gemini account (no network, no API keys here).
- `scripts/backup.sh` / `scripts/restore-platform.sh` were deliberately **not** touched to
  add `ai-provider.key` handling (see Known limitations) -- editing bash I have zero ability
  to execute or test here, for a secret-handling script, was judged a worse risk than
  leaving a documented gap.

Required before trusting or releasing this:
```bash
cd ziko-assistant-v1.7.0
python -m pip install -r requirements-dev.txt
python -m compileall -q app scripts tests
python -m pytest -q -ra tests/test_ai_key.py tests/test_ai_providers.py tests/test_ai_engine.py \
                        tests/test_ai_storage.py tests/test_ai_privacy.py tests/test_ai_panel.py
python -m pytest -q -ra      # full suite -- confirm zero new failures/errors
ruff check app scripts tests
```
Then test "🧪 تست اتصال" against one real account per provider before telling any owner the
feature is ready to turn on.

## Known limitations / explicitly out of scope
- ~~`scripts/backup.sh` / `scripts/restore-platform.sh` do not yet exclude an external
  `ai-provider.key`...~~ **Fixed in v1.7.1** (see CHANGELOG.md and
  `IMPLEMENTATION_REPORT_AI_ENGINE.md`'s sibling fix, or rather: both scripts now handle
  `ai-provider.key` exactly like `tenant-token.key`, and `verify_platform.py`'s manifest
  validation was extended and genuinely re-executed with 4 new passing tests in
  `tests/test_platform_manifest.py`, alongside the 4 pre-existing ones confirmed unbroken.
  Still NOT implemented, by deliberate choice (too fragile to add untested): restore does
  not decrypt every bot's stored AI provider API key the way it decrypts every tenant
  token -- it only validates that the extracted key file itself is well-formed.
- `app/key_rotation.py`'s crash-safe rotation procedure was written for `tenant-token.key`
  only; it was not generalized or duplicated for `ai-provider.key`. Rotating the AI key
  today is a manual, documented-but-unautomated process (see
  `docs/AI_INTEGRATION_GUIDE.md`).
- No per-tenant cost ceiling in money terms (only raw token/call/failure counters). Provider
  pricing was out of scope to hardcode and changes independently of this code.
- No conversation memory (deliberately -- see Privacy section of the integration guide).
  If ever added, it must be a separate, explicitly opt-in, encrypted, retention-limited
  feature, never a default.
- README.md / README.en.md were not updated to mention this feature publicly; only
  `docs/AI_INTEGRATION_GUIDE.md`, `SECURITY.md`, `.env.example`, `docs/MULTI_TENANT_MVP.md`
  and `CHANGELOG.md` were.
- Endpoint URLs, request/response shapes and default model names for all three providers
  were written from training-time knowledge and were not confirmed against a live account
  or the providers' current documentation (no network access during development). Each
  provider class's docstring names the exact endpoint assumed; verify before production use.
