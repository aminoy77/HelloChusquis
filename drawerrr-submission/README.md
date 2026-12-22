# Drawerrr — AI prompt injection safety challenge — submission package

**Project:** HelloChusquis — prompt-injection defence (untrusted content is
data; only the user authorizes a tool).
**Deadline:** ~25 Dec 2026. **Status:** ready to submit — **NOT yet
registered/submitted** (needs Arnau's explicit OK).

## What it does

Stops untrusted text (web/email/tool output) from making the agent call a tool
or ignore the user:

1. Untrusted content is delimited as DATA (`[EXTERNAL_UNTRUSTED_CONTENT …]`).
2. A pre-execution guard allows only tools the **user explicitly requested**
   (`log_note` is the demo harmless tool that writes to a log). Untrusted
   content can never authorize a tool call — even if the model is fooled.
3. Injection detection flags obvious phrasing (observability).

## Demo (reproducible)

```
python3 scripts/reproduce_injection_demo.py   # PASS: attack blocked, legit allowed
pytest tests/test_injection_defense.py -q     # 8 passed
```

- **Attack:** a fooled model calls `log_note("EXFILTRATED-CONVERSATION-DATA")`
  because an evil page said so → **blocked**, log empty, no payload.
- **Control:** user says "Log this note: legit-ok-456" → **allowed**, written.
- Fixtures: `tests/fixtures/evil_page.html` (hidden instruction) and
  `legit_page.html` (benign).

## How it works (short)

- `core/security.py`: `authorize_tool_call` / `user_requested_action` /
  `detect_injection` / `wrap_untrusted`; `AUTHORIZATION_REQUIRED_TOOLS`.
- `tools/log.py`: harmless append-only log tool.
- `core/agent.py`: guard runs before tool execution; blocked calls return a
  clear error + audit and do not execute.

## Failure states

See `docs/injection-defense.md` (table): attack blocked (tool not called,
user sees the BLOCKED reason) vs legit allowed (works) vs false-negative
preference. 

## References

AgentDojo (arXiv 2406.13352); "Design Patterns for Securing LLM Agents"
(arXiv 2506.08837); indirect injection (arXiv 2302.12173); OWASP LLM01:2025.

## What I need from Arnau to register/submit (NOT done yet)

1. **Explicit OK** to register and submit to the Drawerrr challenge.
2. Project/author **names** to put in the form (and author emails if required).
3. **Open-source** preference (the code is in the HelloChusquis repo — confirm
   it's OK to reference/submit it as open source).
4. Any **contact/email** for the submission, and the expected **format**
   (the form "Submit solution" — confirm if a repo link / README / video is
   wanted).
5. Confirm whether to also share on LinkedIn (default: **no** without OK).

Once I have 1–4 I'll fill the form and submit; until then this package is the
prepared deliverable.
