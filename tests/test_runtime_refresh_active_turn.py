"""Reload must not cancel turns/approvals that are still in progress."""

import threading

from core.runtime import AgentRuntime


class _FakeAgent:
    def __init__(self):
        self._turn_lock = threading.Lock()
        self.disposed = False

    def try_acquire_turn(self):
        return self._turn_lock.acquire(blocking=False)

    def release_turn(self):
        self._turn_lock.release()

    def dispose_session(self):
        self.disposed = True


def _make_runtime():
    return AgentRuntime(
        config_loader=lambda interactive=False: {"providers": []},
        agent_factory=lambda config, **kwargs: _FakeAgent(),
    )


def test_refuse_refresh_while_a_session_is_mid_turn():
    runtime = _make_runtime()
    agent = runtime.get("session-1")
    assert agent.try_acquire_turn()

    assert runtime.refresh() is False
    # The in-flight agent must not be disposed/cleared by the refused reload.
    assert agent.disposed is False
    assert runtime.get("session-1") is agent

    agent.release_turn()
    assert runtime.refresh() is True