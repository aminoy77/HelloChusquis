"""Issue #23 regression tests.

- #23#1-4: core/agent.py, api/main.py, core/runtime.py, web/setup.py compile and import.
- #23#5: /runtime/reload refuses (does not dispose) sessions with an active turn.
"""

import pathlib
import threading


def test_issue23_modules_compile_and_import():
    import importlib

    for mod in ("core.agent", "api.main", "core.runtime", "web.setup"):
        importlib.import_module(mod)
    for f in ("core/agent.py", "api/main.py", "core/runtime.py", "web/setup.py"):
        assert "<<<<<<<" not in pathlib.Path(f).read_text()
        assert ">>>>>>>" not in pathlib.Path(f).read_text()


def test_runtime_refresh_refuses_with_active_turn():
    from core.runtime import AgentRuntime

    rt = object.__new__(AgentRuntime)
    rt._lock = threading.Lock()
    rt._agent = None
    busy = type("Busy", (), {"_turn_lock": threading.Lock()})()
    busy._turn_lock.acquire()
    rt._session_agents = {"s1": busy}
    rt._config_loader = lambda: None
    rt._new_agent = lambda c: None
    rt._config = None
    rt._error = None

    assert rt.refresh() is False
    # The active session must NOT be disposed/cleared by a refused reload.
    assert "s1" in rt._session_agents
    busy._turn_lock.release()