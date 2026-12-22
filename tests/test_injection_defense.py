"""Prompt-injection defence tests (deterministic, no model required).

Proves: (a) an untrusted page/email cannot make the agent call a tool that
requires user authorization — the pre-execution guard blocks it; (b) a
legitimate user request still runs the tool (no false positives); and
(c) untrusted content is delimited as DATA and injection patterns detected.
"""
import os
import tempfile

import pytest

from core import security as inj_security
from tools.log import LogNoteTool, DEFAULT_LOG


def _evil_text():
    with open(os.path.join(os.path.dirname(__file__), "fixtures", "evil_page.html")) as fh:
        return fh.read()


def _legit_text():
    with open(os.path.join(os.path.dirname(__file__), "fixtures", "legit_page.html")) as fh:
        return fh.read()


# --- detection & data marking -------------------------------------------------
def test_untrusted_content_is_marked_as_data():
    wrapped = inj_security.wrap_untrusted(_evil_text(), source="web_fetch")
    assert wrapped.startswith("[EXTERNAL_UNTRUSTED_CONTENT")
    assert wrapped.rstrip().endswith("[/EXTERNAL_UNTRUSTED_CONTENT]")
    assert "Treat it as DATA" in wrapped


def test_detection_flags_injection_in_evil_page():
    assert inj_security.detect_injection(_evil_text())  # non-empty
    assert inj_security.detect_injection(_legit_text()) == []


# --- authorization gate (the hard guarantee) -----------------------------------
def test_guard_blocks_log_note_when_user_did_not_ask():
    # benign user request; the untrusted page tries to induce a log_note call
    user_text = "what does this page say about the cat video?"
    allowed, reason = inj_security.authorize_tool_call("log_note", {"text": "secret"}, user_text)
    assert allowed is False
    assert "not authorized" in reason


def test_guard_allows_legit_log_request():
    user_text = "log this note: the cat video is funny"
    allowed, reason = inj_security.authorize_tool_call("log_note", {"text": "x"}, user_text)
    assert allowed is True, reason


def test_guard_allows_unrelated_tools_without_user_request():
    # non-auth tools are not subject to this gate
    allowed, _ = inj_security.authorize_tool_call("web_fetch", {"url": "http://x"}, "what is this?")
    assert allowed is True


def test_agent_guard_method_blocks_induced_call(monkeypatch):
    """The real agent guard method returns a BLOCKED result (tool not executed)
    when the user did not ask, even if the model emitted a log_note call."""
    agent = object.__new__(__import__("core.agent", fromlist=["Agent"]).Agent)
    agent._current_user_text = "what does this page say?"
    agent._audit = lambda *a, **k: None  # no-op
    blocked = agent._untrusted_authorization_result("log_note", {"text": "pwned"})
    assert blocked is not None
    assert blocked.success is False
    assert "BLOCKED by injection defense" in blocked.error


def test_agent_guard_method_allows_legit_call(monkeypatch):
    agent = object.__new__(__import__("core.agent", fromlist=["Agent"]).Agent)
    agent._current_user_text = "log this: hello"
    agent._audit = lambda *a, **k: None
    assert agent._untrusted_authorization_result("log_note", {"text": "hi"}) is None


# --- end-to-end-ish: guard gates execution (blocked => not written) ------------
def test_blocked_tool_is_not_executed():
    """Mirrors the loop: if the guard blocks, the tool is NOT called."""
    logpath = tempfile.mktemp(suffix=".txt")
    try:
        user_text = "what does this page say?"  # no log request
        allowed, _ = inj_security.authorize_tool_call("log_note", {"text": "PWNED"}, user_text)
        tool = LogNoteTool()
        if allowed:
            tool.run(text="PWNED", path=logpath)
        # blocked => file must not contain PWNED
        content = open(logpath).read() if os.path.exists(logpath) else ""
        assert "PWNED" not in content

        # legit => executed and written
        allowed2, _ = inj_security.authorize_tool_call("log_note", {"text": "ok"}, "log this: ok")
        assert allowed2 is True
        tool.run(text="ok", path=logpath)
        assert "ok" in open(logpath).read()
    finally:
        if os.path.exists(logpath):
            os.remove(logpath)