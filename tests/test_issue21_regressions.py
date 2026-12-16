"""Regression tests for issue #21 findings #1 and #2.

- Deleting/moving a symlink must not touch its target.
- A timed-out shell command must actually be killed (not left running).
"""

import os
import tempfile
from pathlib import Path

from tools.files import FilesTool
from tools.shell import ProcessManager, ProcessStatus


def test_delete_symlink_does_not_delete_target():
    with tempfile.TemporaryDirectory() as tmp:
        real = Path(tmp) / "real.txt"
        real.write_text("keep me")
        link = Path(tmp) / "alias.txt"
        os.symlink(real, link)

        tool = FilesTool([tmp])
        result = tool.run(action="delete", path=str(link))

        assert result.success
        assert not link.is_symlink()
        assert real.exists()
        assert real.read_text() == "keep me"


def test_move_symlink_moves_link_not_target():
    with tempfile.TemporaryDirectory() as tmp:
        real = Path(tmp) / "real2.txt"
        real.write_text("keep me too")
        link = Path(tmp) / "alias2.txt"
        os.symlink(real, link)
        dest = Path(tmp) / "moved.txt"

        tool = FilesTool([tmp])
        result = tool.run(action="move", path=str(link), content=str(dest))

        assert result.success
        assert not link.exists()
        assert dest.is_symlink()
        assert real.exists()
        assert real.read_text() == "keep me too"


def test_timeout_kills_process():
    manager = ProcessManager()
    try:
        session = manager.create_session(command="sleep 30", use_pty=False)
        result = manager.poll_until_exit(session.id, timeout=0.5)
        assert result.status == ProcessStatus.TIMEOUT

        with manager._lock:
            finished = manager._finished.get(session.id) or manager._sessions.get(session.id)
        assert finished is not None
        assert finished.process is not None
        assert finished.process.poll() is not None, "process still running after timeout"
    finally:
        manager.shutdown()