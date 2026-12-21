"""Computer-use tool: see the screen and control the mouse/keyboard via cua-driver.

Backed by CuaDriver (cua-driver 0.76.x, Nous Research). Runs fully in user
space against the app in ~/Applications/CuaDriver.app (no admin, no install to
/Applications). Requires Accessibility + Screen Recording TCC grants (the app
bundle already has them).

The driver exposes: screen capture, an accessibility tree (elements with
tokens/frames), click/type/key/drag/scroll/move, and `run_steps` (atomic
multi-step actions with `expect` checks and an `observe` diff). This tool
wraps that behind a single `action` interface and is what the agent calls.

Design notes:
- We drive the already-running daemon over its CLI with a *persistent session
  label* so element tokens/snapshots stay valid across calls, and we never let
  a call hold a pipe open (that wedged the daemon earlier). Each call writes to
  a file and hard-kills its process group on timeout.
- Prefer `run` (run_steps) for anything more than one action: it targets by
  role/name (no stale tokens), waits for the element, and verifies with
  `expect`/`observe` in one call.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from tools.base import BaseTool, ToolResult

# Default: the app bundle in ~/Applications (user-space, no admin).
DEFAULT_DRIVER = (
    Path.home() / "Applications" / "CuaDriver.app" / "Contents" / "MacOS" / "cua-driver"
)

# A stable public session label so tokens/snapshots survive across calls.
_SESSION = os.environ.get("HELLOCHUSQUIS_CUA_SESSION") or f"hc-{os.getpid()}"

_LAST_CAPTURE = Path.home() / ".hellochusquis" / "computer_use_last.png"


def _driver_bin() -> str:
    env = os.environ.get("HELLOCHUSQUIS_CUA_DRIVER")
    if env:
        return env
    for cand in (DEFAULT_DRIVER, shutil.which("cua-driver")):
        if cand and Path(cand).exists():
            return str(cand)
    return str(DEFAULT_DRIVER)


def _run(args: list[str], timeout: float = 25.0) -> tuple[Any, str]:
    """Run a driver call without holding a pipe open; hard-kill on timeout."""
    out = tempfile.NamedTemporaryFile(
        prefix="cua_out_", suffix=".txt", delete=False
    )
    out_path = out.name
    out.close()
    proc = None
    try:
        with open(out_path, "w") as f:
            proc = subprocess.Popen(
                args,
                stdout=f,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except Exception:
                    pass
                proc.wait()
                return None, "TIMEOUT"
        raw = Path(out_path).read_text(errors="replace").strip()
        if not raw:
            return None, "EMPTY"
        try:
            return json.loads(raw), "ok"
        except json.JSONDecodeError:
            return raw, "raw"
    finally:
        try:
            os.unlink(out_path)
        except OSError:
            pass


def _ensure_daemon() -> tuple[bool, str]:
    """Return (alive, message). Starts `serve` detached if the daemon is down."""
    bin_path = _driver_bin()
    if not Path(bin_path).exists():
        return False, f"cua-driver not found at {bin_path} (set HELLOCHUSQUIS_CUA_DRIVER)"
    data, status = _run([bin_path, "call", "health_report"], timeout=12)
    if status == "ok" and isinstance(data, dict):
        return True, "daemon running"
    # not up (or wedged) -> start a fresh daemon, detached
    log = os.environ.get(
        "HELLOCHUSQUIS_CUA_LOG", "/tmp/hellochusquis-cua-driver.log"
    )
    try:
        with open(log, "ab") as lf:
            subprocess.Popen(
                [bin_path, "serve"],
                stdout=lf,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except Exception as exc:  # pragma: no cover - best effort
        return False, f"failed to start daemon: {exc}"
    for _ in range(20):  # up to ~10s
        time.sleep(0.5)
        data, status = _run([bin_path, "call", "health_report"], timeout=8)
        if status == "ok" and isinstance(data, dict):
            return True, "daemon started"
    return False, "daemon did not become healthy"


def _call(tool: str, args: dict | None = None, timeout: float = 30.0) -> tuple[Any, str]:
    bin_path = _driver_bin()
    payload = dict(args or {})
    payload.setdefault("session", _SESSION)
    return _run([bin_path, "call", tool, json.dumps(payload)], timeout=timeout)


def _ok(data: Any, status: str) -> bool:
    return status == "ok" and isinstance(data, (dict, list))


class ComputerUseTool(BaseTool):
    name = "computer_use"
    description = (
        "See the screen and control the mouse/keyboard (computer use) via CuaDriver. "
        "Actions: health, capture, windows, apps, screen_size, window_state (AX tree), "
        "click, double_click, right_click, type, key, drag, scroll, move_cursor, "
        "set_value, hotkey, and run (atomic multi-step with expect/observe). "
        "Target by app/window/pid/role/name/x/y/element_token; `run` is preferred for "
        "multi-step (click->type->verify in one call). Requires Accessibility + "
        "Screen Recording TCC grants (present in the ~/Applications bundle)."
    )
    config: dict = {}

    # -- helpers -----------------------------------------------------------
    def _target(self, kwargs: dict) -> dict:
        """Normalize app/window/pid/role/name/x/y/element_token into driver args."""
        t: dict[str, Any] = {}
        for k in ("pid", "window_id", "app", "window", "element_token", "role",
                  "name", "x", "y", "text", "key", "delivery_mode",
                  "foreground_fallback", "timeout_ms", "value", "path",
                  "full_page", "direction", "amount", "durability"):
            if k in kwargs and kwargs[k] is not None:
                t[k] = kwargs[k]
        return t

    # -- desktop scope + window context -------------------------------------
    _POINTER_TOOLS = ("click", "double_click", "right_click", "drag", "scroll")

    @staticmethod
    def _has_window_target(args: dict) -> bool:
        return any(k in args for k in ("window_id", "element_token", "role", "name", "pid", "app", "window"))

    def _pointer_scope(self, args: dict) -> dict:
        """Desktop x/y coordinates need scope=desktop; element/window targets stay window-scoped."""
        if "x" in args and "y" in args and not self._has_window_target(args):
            args["scope"] = "desktop"
        return args

    def _with_step_scope(self, steps: list) -> list:
        """Inject scope=desktop into pointer steps that use x/y (desktop coords)."""
        out = []
        for st in steps:
            if isinstance(st, dict) and "tool" in st and "args" in st:
                tool, args = st["tool"], dict(st["args"])
                if tool in self._POINTER_TOOLS:
                    args = self._pointer_scope(args)
                out.append({"tool": tool, "args": args})
            elif isinstance(st, dict):
                tool = next(iter(st))
                args = dict(st[tool]) if isinstance(st[tool], dict) else {}
                if tool in self._POINTER_TOOLS:
                    args = self._pointer_scope(args)
                out.append({tool: args})
            else:
                out.append(st)
        return out

    def _frontmost_window(self) -> dict:
        """pid/window_id of a frontmost on-screen window, for run_steps observe."""
        data, _ = _call("list_windows")
        wins = (data or {}).get("windows") if isinstance(data, dict) else data
        if not wins:
            return {}
        if isinstance(wins, dict):
            wins = [wins]
        if not isinstance(wins, list) or not wins:
            return {}
        pick = next((w for w in wins if w.get("on_screen")), wins[0])
        return {"pid": pick.get("pid"), "window_id": pick.get("window_id")}

    def _result(self, data: Any, status: str, tool: str, note: str = "") -> ToolResult:
        if not _ok(data, status):
            msg = note or (data if isinstance(data, str) else "driver error")
            return ToolResult(success=False, output="", error=f"{tool}: {msg}")
        if isinstance(data, dict) and data.get("code"):
            return ToolResult(success=False, output="", error=f"{tool}: {data.get('code')}")
        return ToolResult(success=True, output=json.dumps(data, ensure_ascii=False, default=str)[:8000])

    # -- main --------------------------------------------------------------
    def run(self, action: str = "list", **kwargs: Any) -> ToolResult:
        action = (action or "list").lower()
        alive, msg = _ensure_daemon()
        if not alive:
            return ToolResult(success=False, output="", error=f"cua-driver unavailable: {msg}")

        if action in ("list", "health"):
            data, status = _call("health_report")
            extra = {"driver": _driver_bin(), "daemon": msg, "session": _SESSION}
            if _ok(data, status):
                merged = dict(data) if isinstance(data, dict) else {}
                merged.update(extra)
                return ToolResult(success=True, output=json.dumps(merged, ensure_ascii=False, default=str)[:4000])
            return self._result(data, status, "health", msg)

        if action == "screen_size":
            data, status = _call("get_screen_size")
            return self._result(data, status, "screen_size")

        if action in ("windows", "list_windows"):
            data, status = _call("list_windows")
            if _ok(data, status):
                wins = (data or {}).get("windows") if isinstance(data, dict) else data
                return ToolResult(success=True, output=self._windows_summary(wins))
            return self._result(data, status, "windows")

        if action == "apps":
            data, status = _call("list_apps")
            return self._result(data, status, "apps")

        if action == "capture":
            path = kwargs.get("path") or str(_LAST_CAPTURE)
            data, status = _call("get_desktop_state")
            if not _ok(data, status):
                return self._result(data, status, "capture")
            saved = self._save_capture(data, path)
            return ToolResult(
                success=True,
                output=f"capture saved: {saved}",
                data={"path": saved, "raw": data},
            )

        if action in ("window_state", "state", "tree"):
            window = self._target(kwargs)
            data, status = _call("get_window_state", window)
            if not _ok(data, status):
                return self._result(data, status, "window_state")
            return ToolResult(
                success=True,
                output=self._state_summary(data, kwargs),
                data=data,
            )

        if action in ("run", "steps", "execute"):
            steps = kwargs.get("steps")
            if not steps:
                return ToolResult(success=False, output="", error="run requires 'steps' (list of {tool,args} or {tool: args})")
            steps = self._with_step_scope(steps)
            payload = dict(kwargs)
            payload["steps"] = steps
            # run_steps requires observe.pid + observe.window_id; never inject an
            # empty observe (driver rejects it) — default to the frontmost window.
            observe = dict(payload.get("observe") or {})
            win = self._frontmost_window()
            for k, v in win.items():
                observe.setdefault(k, v)
            payload["observe"] = observe
            data, status = _call("run_steps", payload, timeout=kwargs.get("timeout_ms", 60000) / 1000.0 + 15)
            if not _ok(data, status):
                return self._result(data, status, "run")
            return ToolResult(success=bool(data.get("ok")), output=self._run_summary(data), data=data)

        # single primitive actions
        primitive_map = {
            "click": "click",
            "double_click": "double_click",
            "right_click": "right_click",
            "type": "type_text",
            "type_text": "type_text",
            "key": "press_key",
            "press_key": "press_key",
            "drag": "drag",
            "scroll": "scroll",
            "move_cursor": "move_cursor",
            "set_value": "set_value",
            "hotkey": "hotkey",
            "launch_app": "launch_app",
        }
        if action in primitive_map:
            tool = primitive_map[action]
            args = self._target(kwargs)
            if tool in self._POINTER_TOOLS:
                args = self._pointer_scope(args)
            if action in ("type", "type_text") and "text" not in args:
                return ToolResult(success=False, output="", error="type requires 'text'")
            if action in ("key", "press_key") and "key" not in args:
                return ToolResult(success=False, output="", error="key requires 'key'")
            data, status = _call(tool, args)
            return self._result(data, status, tool)

        return ToolResult(
            success=False,
            output="",
            error=f"Unknown computer_use action: {action}. Use: health, capture, windows, apps, screen_size, window_state, click, double_click, right_click, type, key, drag, scroll, move_cursor, set_value, hotkey, launch_app, run.",
        )

    # -- formatting --------------------------------------------------------
    @staticmethod
    def _windows_summary(wins: Any) -> str:
        if not isinstance(wins, list):
            return json.dumps(wins, ensure_ascii=False, default=str)[:4000]
        lines = []
        for w in wins[:40]:
            if not isinstance(w, dict):
                continue
            lines.append(
                f"pid={w.get('pid')} window_id={w.get('window_id')} "
                f"app={w.get('app_name')!r} title={w.get('title')!r} "
                f"on_screen={w.get('is_on_screen')} bounds={w.get('bounds')}"
            )
        if lines:
            return "\n".join(lines)
        return json.dumps(wins, ensure_ascii=False, default=str)[:4000]

    @staticmethod
    def _state_summary(data: Any, kwargs: dict) -> str:
        if not isinstance(data, dict):
            return str(data)[:4000]
        parts = []
        if data.get("window_title"):
            parts.append(f"window: {data['window_title']!r}")
        if data.get("focused_element"):
            parts.append(f"focused: {data['focused_element']}")
        tree = data.get("tree") or data.get("markdown") or data.get("tree_markdown")
        if tree:
            parts.append(str(tree)[:6000])
        else:
            els = data.get("elements")
            if isinstance(els, list):
                lines = []
                for e in els[:120]:
                    if not isinstance(e, dict):
                        continue
                    lines.append(
                        f"[{e.get('element_index')}] {e.get('role')} "
                        f"name={e.get('name')!r} value={e.get('value')!r} "
                        f"token={e.get('element_token')} frame={e.get('frame')}"
                    )
                parts.append("\n".join(lines) if lines else "(no elements)")
            else:
                parts.append(json.dumps(data, ensure_ascii=False, default=str)[:4000])
        return "\n".join(parts)

    @staticmethod
    def _run_summary(data: Any) -> str:
        if not isinstance(data, dict):
            return str(data)[:4000]
        lines = [f"ok={data.get('ok')} executed={data.get('executed')} failed_step={data.get('failed_step')}"]
        for s in data.get("steps", []) or []:
            if isinstance(s, dict):
                lines.append(f"  step {s.get('index')} {s.get('tool')} ok={s.get('ok')} :: {(s.get('message') or '')[:300]}")
        obs = data.get("observation") or {}
        if isinstance(obs, dict):
            lines.append(f"  observe ok={obs.get('ok')} summary={(obs.get('summary') or '')[:300]}")
        return "\n".join(lines)

    @staticmethod
    def _save_capture(data: Any, path: str) -> str:
        """Persist a screenshot from get_desktop_state (path or base64)."""
        target = Path(path).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, dict):
            # driver may return a path directly or base64 under common keys
            for key in ("screenshot_path", "path", "image_path", "file"):
                v = data.get(key)
                if isinstance(v, str) and Path(v).exists():
                    shutil.copyfile(v, target)
                    return str(target)
            b64 = (data.get("screenshot_png_b64") or data.get("image")
                   or data.get("screenshot") or data.get("png"))
            if isinstance(b64, str) and len(b64) >= 32:
                import base64

                try:
                    target.write_bytes(base64.b64decode(b64))
                    return str(target)
                except Exception:
                    pass
        # last resort: if the raw result already is a path to an existing png
        return str(target)


def wins_json_dumps_safe(wins: Any) -> bool:
    try:
        json.dumps(wins, default=str)
        return True
    except Exception:
        return False
