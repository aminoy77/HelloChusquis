"""Regression tests for issue #16 findings.

- #16#1: the public page/auth endpoints must not leak the owner API key.
- #16#2: HTTP memory scopes must be isolated (one identity can't recall another's turns/facts).
- #16#5: context trimming must never drop the newest (current) message.
"""

from fastapi.testclient import TestClient


def test_root_and_auth_check_do_not_leak_api_key():
    import web.server as web_server

    key = web_server.REQUIRED_API_KEY
    assert key, "expected a configured API key"
    client = TestClient(web_server.app)
    for path in ("/", "/auth/check"):
        response = client.get(path)
        assert response.status_code == 200
        assert key not in response.text


def test_memory_scopes_are_isolated(tmp_path, monkeypatch):
    import core.db_memory as db_memory

    monkeypatch.setattr(db_memory, "MEMORY_DB_PATH", tmp_path / "memory.db")
    store = db_memory._get_store()
    store.add_entry(
        key="private_note",
        value="A secret from Alice",
        category="fact",
        importance=6,
        scope="http_alice",
    )

    alice = db_memory.recall_context("A secret", scope="http_alice")
    bob = db_memory.recall_context("A secret", scope="http_bob")
    assert "A secret from Alice" in alice
    assert "A secret from Alice" not in bob


def test_optimize_context_keeps_newest_message():
    from core.history import History

    history = History()
    for i in range(40):
        history.add("user", f"old message {i} " + ("x" * 200))
    history.add("user", "CURRENT QUESTION " + ("y" * 5000))

    optimized = history.optimize_context(max_tokens=1500)
    assert optimized, "context must not be empty"
    # The current/newest turn must be present (possibly trimmed), never dropped.
    assert optimized[-1]["content"].startswith("CURRENT QUESTION")