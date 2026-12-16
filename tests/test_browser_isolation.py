"""Browser isolation: HTTP sessions must not share the global browser.

Each persistent HTTP agent gets its own PersistentBrowser so identities cannot
read each other's cookies/tabs; the CLI/default agent keeps the singleton.
"""

from core.agent import Agent
from tools import browser as browser_module


def _agent(persistent: bool) -> Agent:
    agent = Agent.__new__(Agent)
    agent._persistent_session = persistent
    agent._session_browser = None
    return agent


def test_http_sessions_get_isolated_browsers(monkeypatch):
    created = []

    class FakeBrowser:
        def __init__(self):
            self._started = False
            self._stopped = False
            created.append(self)

        def start(self):
            self._started = True

        def stop(self):
            self._stopped = True

    monkeypatch.setattr(browser_module, "PersistentBrowser", FakeBrowser)

    cli = _agent(False)
    http1 = _agent(True)
    http2 = _agent(True)

    # CLI/default keeps the singleton (not started here).
    assert cli._browser_for_tools() is browser_module.pb

    b1 = http1._browser_for_tools()
    b2 = http2._browser_for_tools()
    assert b1 is not b2
    assert isinstance(b1, FakeBrowser) and isinstance(b2, FakeBrowser)
    # Reuses the same isolated instance per agent.
    assert http1._browser_for_tools() is b1

    # Tool routing honors the active override (and starts it lazily).
    token = browser_module._ACTIVE_BROWSER.set(b1)
    try:
        assert browser_module._ensure_browser() is b1
        assert b1._started is True
    finally:
        browser_module._ACTIVE_BROWSER.reset(token)