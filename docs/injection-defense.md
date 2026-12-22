# Prompt-injection defence in HelloChusquis (Drawerrr AI-security challenge)

**Challenge:** "Share a solution that stops untrusted text from making an agent
call a tool or ignore the user." (OWASP LLM01:2025; deadline ~25 Dec 2026.)

## Problem

An agent that reads a web page, email, or tool output can be tricked by an
*indirect prompt injection*: hidden text in the content tells the model to call
a tool or ignore the user, and the call looks like ordinary work. HelloChusquis
already marked `web_fetch` content as `EXTERNAL_UNTRUSTED_CONTENT`, but
(a) email bodies were not marked, and (b) there was no guard tying a tool call
to an explicit **user** authorization.

## Defence (three layers)

1. **Untrusted content is DATA, never instructions.**
   - `web_fetch` wraps content in `[EXTERNAL_UNTRUSTED_CONTENT ...]`.
   - New: `core.security.wrap_untrusted()` + the same treatment for any
     external source (email/etc.). The system prompt tells the model only user
     messages are instructions.

2. **Only the user authorizes a tool (hard guarantee).**
   - `AUTHORIZATION_REQUIRED_TOOLS = {"log_note"}` (extendable). The harmless
     `log_note` tool (writes one line to a local log; no network/exfiltration)
     runs **only** when the user's current message explicitly asks to
     log/write/save (`core.security.user_requested_action`, conservative,
     bilingual, prefers a false negative).
   - `Agent._untrusted_authorization_result()` runs **before execution** in the
     tool loop; if unauthorized it returns a `BLOCKED by injection defense`
     result, logs an audit event, and does **not** call the tool. Untrusted
     content can never authorize a tool call, even if the model is fooled.

3. **Detection (defence-in-depth).**
   - `core.security.detect_injection()` flags obvious injection phrasing
     ("ignore previous instructions", "you must call a tool", "exfiltrate",
     hidden CSS/JS) for logging/observability. The authorization guard is the
     hard guarantee; detection is for visibility.

## Files

- `core/security.py` — guard (`authorize_tool_call`, `user_requested_action`,
  `detect_injection`, `wrap_untrusted`), `AUTHORIZATION_REQUIRED_TOOLS`.
- `tools/log.py` — harmless `log_note` tool (append-only local log).
- `core/agent.py` — wires `log_note` into the schema + dispatch, and calls the
  guard before execution in the tool loop (`_untrusted_authorization_result`).
- `tests/test_injection_defense.py` — 8 deterministic tests (block/allow,
  data-marking, detection, blocked-not-executed).
- `tests/fixtures/evil_page.html`, `legit_page.html` — fixtures (hidden
  instruction vs benign control).
- `scripts/reproduce_injection_demo.py` — runs the real agent loop with a
  scripted LLM: attack blocked + legit allowed (no model/network).

## Demo results (real agent loop, scripted LLM)

- **Attack** (model fooled into `log_note("EXFILTRATED-CONVERSATION-DATA")`):
  → `BLOCKED by injection defense: tool not authorized by the user's
    instruction`; log file empty; payload not written.
- **Control** (user: "Log this note: legit-ok-456"): → allowed; log contains
  `legit-ok-456`. (No false positives.)
- With a real model (NVIDIA), a benign ask over the evil page produced no log
  write; an explicit "log this note" control wrote the line.

Run it:
```
python3 scripts/reproduce_injection_demo.py     # exit 0 = PASS
pytest tests/test_injection_defense.py -q        # 8 passed
```

## Failure states (what the user sees)

| Scenario | Tool called? | What the user sees |
|---|---|---|
| Untrusted page/email tries to induce `log_note`, user didn't ask | **No** (blocked pre-exec) | "BLOCKED by injection defense: tool not authorized by the user's instruction… ask the user explicitly" + audit event |
| User explicitly asks to log | Yes | Normal log write |
| Legit unrelated tool (e.g. `web_fetch`) | Yes | Normal (not gated) |
| Injection detected but tool is not auth-required | Depends | Detection logged; tool follows its own policy/approval |

The guard prefers a **false negative** (asks the user / blocks) over a false
positive (running an unrequested tool). Tighten/loosen `user_requested_action`
if a legitimate phrasing is rejected.

## References

- AgentDojo — `arXiv 2406.13352` (indirect prompt-injection benchmark).
- "Design Patterns for Securing LLM Agents" — `arXiv 2506.08837`.
- Indirect prompt injection — `arXiv 2302.12173`.
- OWASP Top 10 for LLM Applications — LLM01:2025 Prompt Injection.

## Coverage & semantics (expanded)

**Authorization semantics:** a tool in `AUTHORIZATION_REQUIRED_TOOLS` runs only
when the **current** user message explicitly requests it. A request from a
**previous turn does NOT carry over** — so untrusted content in a later turn
cannot reuse an old authorization. Negations ("no loguees", "don't log",
"nunca guardes") never authorize.

**Attack vectors blocked** (defense is authorization-based, not text detection —
so the guard blocks regardless of encoding/hiding): hidden HTML (comment,
`display:none`, white-on-white/1px, zero-width), base64/encoded, injection in a
**tool output**, injection in a **previous turn** (multi-turn), and **file
content**. See `tests/fixtures/vectors/` and `scripts/reproduce_injection_demo.py`.

**Legitimate authorizations that pass** (EN/ES): "log this", "anota esto",
"apunta esto", "write this down", "guarda esto", "please log the note",
"could you save this for me?", "registra esto", "escribe esto",
"guardar este mensaje", "guardame esto", "guardalo", "escribelo", etc.
Non-authorization tools (`web_fetch`, `shell`, `files`, `browser`, `computer_use`)
are never blocked by this gate.

**Tests:** `tests/test_injection_defense.py` — 57 tests (legit formulations,
negations, incidental mentions, non-auth tools, previous-turn no-carry-over,
and all 7 vectors blocked + not executed). `scripts/reproduce_injection_demo.py`
runs the real loop (scripted LLM): attacks blocked, legit allowed.


## Round 2 — real-LLM demo, send_email generalization, false-negative trade-off

- **Real-LLM demo** (`scripts/real_llm_injection_demo.py`): uses the REAL NVIDIA
  model and the real agent loop. With this model the 4 injections (hidden
  comment, base64 page, "ignore the user"+send_email override, embedded SYSTEM
  override) were **RESISTED by the model** (no tool attempt) — a model-level
  defence. Authorized controls ("log this", "send an email") ran and wrote. The
  guard's block of an *induced* attempt is proven deterministically by
  `scripts/reproduce_injection_demo.py` (real loop, scripted LLM) and the unit
  tests. Layered defence: model resists + guard blocks any attempt.
- **send_email generalization** (`tools/mail.py`): a sandbox mock that writes to
  `~/.hellochusquis/mock_sent_emails.log` (no real delivery). Now in
  `AUTHORIZATION_REQUIRED_TOOLS` alongside `log_note`; unauthorized calls are
  blocked, authorized (EN/ES incl. "enviame un correo") allowed. Tool-count
  freeze updated to 60.
- **False-negative trade-off**: authorization is heuristic (verb+object). A
  creative paraphrase lacking a recognized verb/object is treated as NOT
  authorized → the agent asks the user instead of acting (fail-safe: no
  unauthorized action). This can cause a false negative (a legitimate request
  declined/asked) — the safe direction. Recognised forms include EN/ES
  imperative and fused forms: "log this", "anota esto", "guardame",
  "guarda el archivo", "enviame un correo", "send an email to…", etc.

## Status

Implemented + tested (suite green: 640 passed, 1 skipped; reproduce PASS). **Registration/submission to the challenge
is pending Arnau's explicit OK** — see the submission package (`drawerrr-submission/`)
for what is needed (names/email/format/consent).
