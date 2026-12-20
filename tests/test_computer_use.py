"""Tests for the computer_use tool (CuaDriver desktop control).

Unit tests fake the driver transport (`_ensure_daemon`/`_call`) so they run in
CI without a display or the daemon. The real end-to-end test skips unless this
is a macOS machine with the driver daemon healthy; it exercises a genuine
capture + click/type/verify on a TextEdit document.
"""

import base64
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tools import computer_use as cu
from tools.computer_use import ComputerUseTool

# 1x1 transparent PNG (valid, tiny) for fake capture payloads.
TINY_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8z8BQDwAEhQ"
    "GAhKmMIQAAAABJRU5ErkJggg=="
)


@pytest.fixture
def tool():
    return ComputerUseTool()


@pytest.fixture
def fake_driver(monkeypatch):
    """Patch the transport: daemon up, every _call returns a canned payload."""
    monkeypatch.setattr(cu, "_ensure_daemon", lambda: (True, "fake daemon"))

    def _call(tool_name, args=None, timeout=30.0):
        if tool_name == "get_screen_size":
            return {"width": 1440, "height": 900, "scale_factor": 2.0}, "ok"
        if tool_name == "list_windows":
            return {
                "windows": [
                    {"pid": 1, "window_id": 2, "app_name": "TextEdit",
                     "title": "Untitled", "is_on_screen": True,
                     "bounds": {"x": 0, "y": 0, "w": 800, "h": 600}},
                ]
            }, "ok"
        if tool_name == "health_report":
            return {"build": {"version": "0.76.3"}, "checks": [
                {"name": "tcc_accessibility", "status": "pass"}]}, "ok"
        if tool_name == "get_desktop_state":
            return {"screenshot_png_b64": TINY_PNG_B64, "width": 1, "height": 1}, "ok"
        if tool_name == "run_steps":
            return {
                "ok": True, "executed": 3, "failed_step": None,
                "steps": [{"index": 0, "tool": "click", "ok": True},
                         {"index": 1, "tool": "type_text", "ok": True},
                         {"index": 2, "tool": "expect", "ok": True}],
                "observation": {"ok": True, "summary": "changed"},
            }, "ok"
        return {}, "ok"

    monkeypatch.setattr(cu, "_call", _call)
    return _call


def test_health_ok(tool, fake_driver):
    r = tool.run(action="health")
    assert r.success
    assert "0.76.3" in r.output


def test_screen_size(tool, fake_driver):
    r = tool.run(action="screen_size")
    assert r.success
    assert "1440" in r.output


def test_windows_summary(tool, fake_driver):
    r = tool.run(action="windows")
    assert r.success
    assert "TextEdit" in r.output and "Untitled" in r.output


def test_capture_saves_png(tool, fake_driver, tmp_path):
    out = tmp_path / "shot.png"
    r = tool.run(action="capture", path=str(out))
    assert r.success
    assert out.exists()
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_run_returns_observation(tool, fake_driver):
    r = tool.run(action="run", steps=[{"click": {"role": "textfield", "nth": 0}}])
    assert r.success
    assert "executed=3" in r.output
    assert "ok=True" in r.output


def test_run_requires_steps(tool, fake_driver):
    r = tool.run(action="run")
    assert not r.success
    assert "steps" in (r.error or "").lower()


def test_unknown_action(tool, fake_driver):
    r = tool.run(action="bogus")
    assert not r.success
    assert "Unknown" in (r.error or "")


def test_type_requires_text(tool, fake_driver):
    r = tool.run(action="type")
    assert not r.success
    assert "text" in (r.error or "").lower()


def test_key_requires_key(tool, fake_driver):
    r = tool.run(action="key")
    assert not r.success
    assert "key" in (r.error or "").lower()


def test_passes_steps_through_to_driver(tool, fake_driver):
    seen = {}
    import tools.computer_use as mod

    original = mod._call

    def _call(tool_name, args=None, timeout=30.0):
        seen["tool"] = tool_name
        seen["args"] = args
        return {"ok": True, "executed": 1, "steps": [], "observation": {}}, "ok"

    mod._call = _call
    try:
        r = tool.run(action="run", app="TextEdit", window="Untitled",
                     steps=[{"type_text": {"role": "textfield", "text": "hi"}}])
        assert r.success
        assert seen["tool"] == "run_steps"
        assert seen["args"]["app"] == "TextEdit"
        assert seen["args"]["steps"][0]["type_text"]["text"] == "hi"
        assert seen["args"].get("observe") == {}
    finally:
        mod._call = original


# ---------------------------------------------------------------------------
# Real end-to-end (skips without macOS + driver daemon + a display)
# ---------------------------------------------------------------------------

def _real_env_ready() -> bool:
    if sys.platform != "darwin":
        return False
    if shutil.which("osascript") is None:
        return False
    bin_path = os.environ.get("HELLOCHUSQUIS_CUA_DRIVER") or (
        Path.home() / "Applications" / "CuaDriver.app" / "Contents" / "MacOS" / "cua-driver"
    )
    if not Path(bin_path).exists():
        return False
    data, status = cu._run([bin_path, "call", "health_report"], timeout=12)
    return status == "ok" and isinstance(data, dict)


@pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS + display")
def test_real_e2e_capture_and_run(tmp_path):
    if not _real_env_ready():
        pytest.skip("cua-driver daemon not healthy")
    tool = ComputerUseTool()
    # open a blank TextEdit document (no Open dialog)
    subprocess.run(
        ["osascript", "-e", 'tell application "TextEdit" to activate',
         "-e", "delay 1", "-e", 'tell application "TextEdit" to make new document'],
        check=False,
    )
    time.sleep(4)

    # real capture
    png = tmp_path / "real.png"
    cap = tool.run(action="capture", path=str(png))
    assert cap.success, cap.error
    assert png.exists() and png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

    # real click -> type -> expect -> observe on the blank document
    marker = "Hello from HelloChusquis computer_use e2e"
    r = tool.run(
        action="run",
        app="TextEdit",
        window="Untitled",
        steps=[
            {"click": {"role": "textfield", "nth": 0}},
            {"type_text": {"role": "textfield", "nth": 0, "text": marker}},
            {"expect": {"role": "textfield", "nth": 0, "value_contains": marker}},
        ],
        observe={},
    )
    assert r.success, r.error
    data = r.data or {}
    assert data.get("ok") is True
    assert data.get("executed") == 3
    assert data.get("failed_step") is None
