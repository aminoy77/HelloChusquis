"""Issue #28 regression tests.

- #28#1: `setup --quick` dispatches to run_quick_setup (not the web assistant).
- #28#2: the wheel ships web/assets/logo-primary.png.
- #28#3: isolated subagent reports the diff captured before cleanup.
- #28#4: Groq-only + required tools raises a clear error (no silent tool drop).
- #28#5: chat_with_retry honours a deadline (bounded network call).
"""

import contextlib
import glob
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

import cli
from core import subagents
from core.provider import Provider, ProviderPool
from core.subagents import SubAgentDef, run_one


def test_cli_setup_quick_calls_quick_setup(monkeypatch):
    calls = {}
    import core.setup as core_setup
    import web.setup as web_setup
    monkeypatch.setattr(core_setup, "run_quick_setup", lambda: calls.setdefault("quick", True))
    monkeypatch.setattr(web_setup, "run_setup_frontend", lambda: calls.setdefault("frontend", True))
    monkeypatch.setattr(sys, "argv", ["hellochusquis", "setup", "--quick"])
    cli.main()
    assert calls.get("quick") is True
    assert "frontend" not in calls


def test_pyproject_includes_web_assets():
    text = Path("pyproject.toml").read_text()
    assert '"web" = ["*.html", "*.png", "assets/*.png"]' in text


def test_wheel_contains_web_logo(tmp_path):
    out = tmp_path / "wheel"
    subprocess.run(
        [sys.executable, "-m", "pip", "wheel", ".", "-w", str(out), "--no-deps", "-q"],
        check=True, cwd=".",
    )
    whl = glob.glob(str(out / "*.whl"))[0]
    names = zipfile.ZipFile(whl).namelist()
    assert any(n.endswith("web/assets/logo-primary.png") for n in names)


def _groq_only_pool():
    return ProviderPool(config={"providers": [
        {"name": "groq", "base_url": "https://api.groq.com/openai",
         "api_key": "x", "model": "m", "priority": 0},
    ]})


def test_groq_only_with_tools_raises_clear_error():
    pool = _groq_only_pool()
    with pytest.raises(RuntimeError, match="tool-capable"):
        pool.chat([{"role": "user", "content": "hi"}],
                  tools=[{"type": "function", "function": {"name": "f"}}])


def test_chat_with_retry_deadline_breaks_immediately():
    pool = _groq_only_pool()
    calls = {"n": 0}
    orig = pool.chat

    def fake_chat(*a, **k):
        calls["n"] += 1
        return {"choices": []}

    pool.chat = fake_chat
    with pytest.raises(RuntimeError):
        pool.chat_with_retry([{"role": "user", "content": "x"}],
                             deadline=time.monotonic() - 1)
    assert calls["n"] == 0


def _git_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
    (repo / "a.txt").write_text("a")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "init"], check=True)
    return repo


def test_subagent_isolated_captures_diff_before_cleanup(tmp_path, monkeypatch):
    repo = _git_repo(tmp_path)
    wt = tmp_path / "wt"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(wt)], check=True)
    (wt / "changed.txt").write_text("agent change")

    @contextlib.contextmanager
    def fake_git_worktree(repo):
        yield wt
        subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)],
                       capture_output=True)

    monkeypatch.setattr(subagents, "git_worktree", fake_git_worktree)

    class StubPool:
        def chat_with_retry(self, messages, tools=None, **kw):
            return {"choices": [{"message": {"role": "assistant", "content": "done"}}]}

    subdef = SubAgentDef(name="t", description="d", instructions="i", tools=(), isolated=True)
    res = run_one(StubPool(), [], lambda *a, **k: None, subdef, "task",
                  isolated=True, repo=str(repo))
    assert "changed.txt" in res.output

def test_code_tool_timeout_returns_with_detached_child():
    # A detached child (setsid) inherits the stdout/stderr pipes and keeps them
    # open; the readers must not join() unbounded or run() hangs past the timeout.
    from tools.code import CodeTool

    class FastTool(CodeTool):
        TIMEOUT_SECONDS = 1

    code = (
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)'],\n"
        "                 start_new_session=True)\n"
        "time.sleep(30)\n"
    )
    tool = FastTool()
    tool.TIMEOUT_SECONDS = 1
    import time as t
    start = t.monotonic()
    res = tool.run(code)
    elapsed = t.monotonic() - start
    assert res.success is False
    assert elapsed < 12, f"run() blocked for {elapsed:.1f}s (unbounded reader join)"
