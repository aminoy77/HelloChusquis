"""Auth-disabled mode must not expose the agent to non-loopback peers.

`HELLOCHUSQUIS_AUTH=0` is a local-development convenience. The CLI launcher
re-enables auth for non-loopback binds, but a directly imported ASGI app
(`uvicorn web.server:app --host 0.0.0.0`) skips that launcher. The middleware
must therefore refuse non-loopback peers itself.
"""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.http_auth import AuthMiddleware, _is_loopback_host


def _make_app(auth_enabled: bool) -> FastAPI:
    app = FastAPI()

    @app.get("/public")
    def public():
        return {"ok": True}

    @app.get("/protected")
    def protected():
        return {"owner": True}

    app.add_middleware(
        AuthMiddleware,
        required_api_key="test-key",
        auth_enabled=auth_enabled,
        public_get_paths=("/public",),
        public_paths=(),
    )
    return app


def test_is_loopback_host():
    assert _is_loopback_host("127.0.0.1")
    assert _is_loopback_host("127.1.2.3")
    assert _is_loopback_host("::1")
    assert _is_loopback_host("[::1]")
    assert _is_loopback_host("localhost")
    assert not _is_loopback_host("0.0.0.0")
    assert not _is_loopback_host("203.0.113.5")
    assert not _is_loopback_host("example.com")
    assert not _is_loopback_host(None)
    assert not _is_loopback_host("")


def test_auth_disabled_allows_loopback_but_rejects_remote():
    app = _make_app(auth_enabled=False)

    remote = TestClient(app, client=("203.0.113.5", 12345))
    assert remote.get("/public").status_code == 401
    assert remote.get("/protected").status_code == 401

    local = TestClient(app, client=("127.0.0.1", 12345))
    assert local.get("/public").status_code == 200