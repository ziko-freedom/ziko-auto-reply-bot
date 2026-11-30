# IMPLEMENTATION_REPORT.md — VIP Exemptions: Hour Window + Typing Pause (v1.9.1)

## Scope
Completes the VIP segment behavioural effects (v1.9.0 shipped only the minimum-interval
exemption; the other two options from the original decision step -- hour-window
exemption and no typing pause -- are added here).

## What changed
`app/services/auto_reply.py::_handle_business_message` policy-gate section was
refactored: the segment lookup, previously inline and specific to the min-interval check,
is now a single lazy async closure (`_vip()`) with `nonlocal`-cached state, shared across
three call sites:
1. The status's own hour window (`_hour_allowed`) -- new.
2. The status's minimum reply interval -- unchanged behaviour, now sharing the cache.
3. The typing pause (`typing_delay`) -- new; set to 0 when the contact is VIP.

Each call site only triggers the actual `get_contact_segment` database call if that gate
would otherwise have blocked or delayed the reply AND no earlier gate in the same message
already resolved it -- so a single VIP contact's message costs at most one segment query
regardless of how many of the three settings are configured, and a bot using none of them
costs zero.

## A design boundary respected, not expanded
The original decision offered "VIP exempt from the owner's global working-hours schedule"
as a *conceptually adjacent* idea, but the actual option text said "خارج از بازهی ساعتی
تنظیمشدهی **وضعیت**" -- the STATUS's own hour window, a per-status setting
(`active_from_hour`/`active_to_hour`), not the owner's separate global schedule
(`app/schedule.py`, configured in "⏰ زمانبندی و تایپ", v1.6). Only the status-level window
was exempted; the owner's global schedule (`schedule.reply_allowed`) still applies to VIP
contacts exactly as before. This distinction is documented explicitly in
`docs/BASIC_CRM.md` and the code comment, since it is easy to conflate the two.

## Verification status
Same sandbox limitation as every other feature this session (no `aiogram`/`aiosqlite`).
What was genuinely executed:
- `_hour_allowed`'s boundary logic (no window / normal window / overnight window), pure
  function, run directly.
- The exact control-flow shape of the lazy-cached `_vip()` closure -- reproduced faithfully
  in plain Python (counters standing in for the real DB call) and executed for: zero
  lookups when nothing would block; exactly one shared lookup across all three gates when
  several would otherwise need it; and fail-safe behaviour (a lookup exception enforces
  the gate, never bypasses it) -- all passed as designed.

NOT executed (needs `aiogram`/`aiosqlite`): the 6 new pytest cases in
`tests/test_contact_segment_behavior.py` end to end against the real
`BusinessMessageEngine`. They were written to mirror the exact verified control-flow
pattern and reviewed carefully against the committed code, but run them before trusting
this:
```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q -ra tests/test_contact_segment_behavior.py
python -m pytest -q -ra      # full suite -- confirm zero new failures/errors
```
