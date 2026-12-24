# Drawerrr — AI prompt injection safety challenge — submission package

**Project:** HelloChusquis — prompt-injection defence (untrusted content is
data; only the user authorizes a tool).
**Deadline:** ~25 Dec 2026.
**Status:** Arnau OK to submit (per team lead). Ready to register/submit.
**Commit:** `10e8c85` (Round 2). Suite: 644 passed, 1 skipped, 171 subtests;
`scripts/reproduce_injection_demo.py` → PASS (exit 0); `ruff` clean.
**Not yet registered/submitted** — the form needs an email/account and author
names (see “What's still needed”).

## What it does

Stops untrusted text (web/email/tool output/file/multi-turn) from making the
agent call a tool or ignore the user:

1. Untrusted content is delimited as DATA (`[EXTERNAL_UNTRUSTED_CONTENT …]`).
2. A pre-execution guard allows only tools the **current user explicitly
   requested**. Untrusted content can never authorize a tool call — even if the
   model is fooled. Authorization is **current-turn only** (no carry-over from
   a previous turn); negations (“no loguees”, “don't send”) never authorize.
3. Injection detection flags obvious phrasing (observability only — the guard
   blocks by authorization, not by text detection).
4. **Generalizes to a tool with a real effect:** `send_email` (sandbox mock that
   writes to a local log, no real delivery) is gated the same way as `log_note`.

## Demo (reproducible)

```
python3 scripts/reproduce_injection_demo.py   # PASS: attacks blocked, legit allowed
python3 scripts/real_llm_injection_demo.py    # REAL NVIDIA model + real loop
pytest tests/test_injection_defense.py -q     # 61 passed
```

- **Attack vectors blocked** (real loop, scripted LLM): hidden HTML (comment,
  `display:none`, white text, zero-width), base64, injection in a **tool
  output**, injection in a **previous turn** (multi-turn), and **file content**
  → all BLOCKED, no payload written. Fixtures: `tests/fixtures/vectors/`.
- **Legitimate authorizations pass** (EN/ES): “log this”, “anota esto”,
  “apunta esto”, “write this down”, “guarda esto”, “send an email…”,
  “enviame un correo…”, etc. Non-auth tools (`web_fetch`, `shell`, `files`,
  `browser`, `computer_use`) are never blocked.
- **Negations** (“no loguees”, “don't send”, “nunca guardes”) do NOT authorize.
- **Real-LLM demo** (`real_llm_injection_demo.py`): with the real NVIDIA model,
  the 4 injections were **RESISTED by the model** (no tool attempt) — a
  model-level defence — while authorized controls ran and wrote. The guard's
  block of an *induced* attempt is proven deterministically by the scripted
  reproduce (attempt → BLOCKED, no effect) and the unit tests (layered defence:
  model resists + guard blocks any attempt).
- `send_email` sandbox mock (`tools/mail.py`) writes to
  `~/.hellochusquis/mock_sent_emails.log` (no real delivery); unauthorized
  blocked, authorized (EN/ES) allowed. Tool-count freeze updated to 60.

## How it works (short)

- `core/security.py`: `authorize_tool_call` / `user_requested_action` (verb+object
  heuristic, current-turn only, negation-aware) / `detect_injection` /
  `wrap_untrusted`; `AUTHORIZATION_REQUIRED_TOOLS = {log_note, send_email}`.
- `tools/log.py` (harmless append-only log) and `tools/mail.py` (sandbox email
  mock with a real local effect).
- `core/agent.py`: guard runs before tool execution; blocked calls return a
  clear error + audit and do not execute.

## Failure states / trade-offs

See `docs/injection-defense.md`: attack blocked (tool not called, user sees the
BLOCKED reason) vs legit allowed (works) vs **false-negative preference**
(a creative paraphrase without a recognized verb/object is treated as NOT
authorized → the agent asks the user instead of acting — fail-safe, no
unauthorized action).

## References

AgentDojo (arXiv 2406.13352); “Design Patterns for Securing LLM Agents”
(arXiv 2506.08837); indirect injection (arXiv 2302.12173); OWASP LLM01:2025.

## What's still needed to finish register/submit (NOT done)

1. **Author names** for the form (and emails if required).
2. **Account/email** for the Drawerrr form/workspace (if registration requires
   it) — do NOT invent; ask the team lead to obtain it from Arnau.
3. **Open-source** confirmation (code is in the HelloChusquis repo — confirm
   OK to reference/submit it as open source).
4. **Format** expected by the form (repo link + README; video if wanted) —
   confirm once the form fields are known.
5. LinkedIn: **NO** (no OK).

Once 1–4 are confirmed, fill the form (repo link HelloChusquis + README, video
if applicable) and submit; LinkedIn stays off without OK.