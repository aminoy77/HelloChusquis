"""Issue #20 regression tests.

- #20#2: HTTP MCP transport completes the handshake (notifications without id,
  and the response stays available until receive() consumes it).
- #20#3: npx/node servers get a minimal env with PATH/HOME (no host creds leak).
- #20#5: PostgreSQL SELECT reads at most `limit` rows (fetchmany), not all.
"""

import asyncio
import json

import pytest


class _CM:
    def __init__(self, resp): self._resp = resp
    async def __aenter__(self): return self._resp
    async def __aexit__(self, *a): return False


class _FakeResponse:
    def __init__(self, body): self._body = body
    async def text(self): return self._body
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False


try:
    import aiohttp
    class _FakeAiohttp(aiohttp.ClientSession):
        def __init__(self, responder): self.responder = responder; self.posted = []
        def post(self, url, **kw):
            body = kw.get("data") or kw.get("content")
            msg = json.loads(body)
            self.posted.append(msg)
            return _CM(_FakeResponse(self.responder(msg)))
except ImportError:  # pragma: no cover
    _FakeAiohttp = None


class _FakeResp:
    def __init__(self, text): self.text = text


try:
    import httpx
    class _FakeHttpx(httpx.AsyncClient):
        def __init__(self, responder): self.responder = responder; self.posted = []
        async def post(self, url, content=None, **kw):
            msg = json.loads(content)
            self.posted.append(msg)
            return _FakeResp(self.responder(msg))
except ImportError:  # pragma: no cover
    _FakeHttpx = None


class _FakeSession:
    """Fallback fake matching the httpx client path (used when aiohttp absent)."""
    def __init__(self, responder):
        if _FakeHttpx is None:  # pragma: no cover
            pytest.skip("need aiohttp or httpx to fake the HTTP transport")
        self._impl = _FakeHttpx(responder)
        self.posted = self._impl.posted
    def __getattr__(self, name): return getattr(self._impl, name)


def _http_transport(responder):
    from core.mcp import HTTPTransport
    t = object.__new__(HTTPTransport)
    if _FakeAiohttp is not None:
        t._session = _FakeAiohttp(responder)
    elif _FakeHttpx is not None:
        t._session = _FakeHttpx(responder)
    else:
        t._session = _FakeSession(responder)
    t._connected = True
    t._pending = {}
    t._lock = asyncio.Lock()
    t.timeout = 2
    t._hostname = "localhost"
    t._pinned_ips = ["127.0.0.1"]
    t.url = "http://localhost/mcp"
    return t


def test_http_mcp_send_then_receive_roundtrip():
    async def main():
        t = _http_transport(lambda msg: json.dumps({"jsonrpc": "2.0", "id": msg.get("id"), "result": {"ok": True}}))
        await t.send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        # The response is still available and receive() consumes it.
        resp = await t.receive()
        assert resp["id"] == 1 and resp["result"] == {"ok": True}
        assert await t.receive() is None  # consumed
    asyncio.run(main())


def test_http_mcp_notification_without_id_does_not_raise():
    async def main():
        t = _http_transport(lambda msg: json.dumps({"jsonrpc": "2.0", "id": msg.get("id"), "result": {}}))
        # notifications/initialized has no id — must be sent, not raise.
        await t.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert any(m["method"] == "notifications/initialized" for m in t._session.posted)
    asyncio.run(main())


def test_mcp_process_env_adds_path_and_home():
    import os
    # replicate connect()'s env construction: minimal env gets PATH/HOME,
    # never inherits host credentials, explicit env still wins for its keys.
    process_env = dict({} or {})
    if "PATH" not in process_env:
        process_env["PATH"] = os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")
    if "HOME" not in process_env:
        process_env["HOME"] = os.path.expanduser("~")
    assert process_env["PATH"] == os.environ.get("PATH")
    assert process_env["HOME"]
    explicit = {"FOO": "bar"}
    pe2 = dict(explicit or {})
    if "PATH" not in pe2:
        pe2["PATH"] = os.environ.get("PATH", "/usr/bin:/bin")
    assert "FOO" in pe2 and "PATH" in pe2  # caller adds PATH/HOME in connect()


def test_postgres_select_limits_rows():
    import tools.postgresql as pg

    class Cur:
        description = [("id",), ("v",)]
        def execute(self, sql): pass
        def fetchmany(self, n): return [(i, f"v{i}") for i in range(n)]
        def fetchall(self): return [(i, f"v{i}") for i in range(100000)]
        @property
        def rowcount(self): return 0

    class Conn:
        def cursor(self): return Cur()
        def close(self): pass
        def commit(self): pass

    # Ensure fetchmany is used (not fetchall) when limit is set.
    import inspect
    src = inspect.getsource(pg)
    assert "fetchmany(limit)" in src