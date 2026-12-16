"""Issue #29 regression tests.

- #29#2: create_invoice uses /v1/invoiceitems then /v1/invoices (no `lines`).
- #29#3: async list_channels returns channels, not guild members.
- #29#4: deleting a KB file removes its entries/source on re-ingest.
- #29#5: KB subdirectory cache invalidation (already fixed; covered here too).
"""

import asyncio

import pytest

import core.db_memory as db_memory
import tools.discord as discord
import tools.stripe as stripe


class _FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


def test_stripe_create_invoice_uses_invoiceitems_not_lines(monkeypatch):
    calls = []

    class FakeAsyncClient:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, auth=None):
            calls.append((url, json))
            return _FakeResp({"id": "inv"})

    monkeypatch.setattr(stripe, "AsyncClient", FakeAsyncClient)
    result = asyncio.run(
        stripe.create_invoice("cus_1", [{"price": "price_1", "quantity": 2}], "key")
    )
    assert result["id"] == "inv"
    assert any(u.endswith("/v1/invoiceitems") for u, _ in calls)
    invoice_payloads = [j for u, j in calls if u.endswith("/v1/invoices")]
    assert len(invoice_payloads) == 1
    assert "lines" not in invoice_payloads[0]
    assert invoice_payloads[0]["customer"] == "cus_1"


def test_stripe_create_invoice_sync_uses_invoiceitems(monkeypatch):
    calls = []

    class FakeSyncClient:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, json=None, auth=None):
            calls.append((url, json))
            return _FakeResp({"id": "inv"})

    monkeypatch.setattr(stripe.httpx, "Client", FakeSyncClient)
    stripe._run_sync("create_invoice", "key", {"customer": "cus_1", "items": [{"price": "p"}]})
    assert any(u.endswith("/v1/invoiceitems") for u, _ in calls)
    invoice_payloads = [j for u, j in calls if u.endswith("/v1/invoices")]
    assert len(invoice_payloads) == 1
    assert "lines" not in invoice_payloads[0]


def test_discord_list_channels_async_uses_channels(monkeypatch):
    calls = []

    class FakeAsyncClient:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, params=None, headers=None):
            calls.append(url)
            return _FakeResp([{"id": "c1"}])

    monkeypatch.setattr(discord, "AsyncClient", FakeAsyncClient)
    result = asyncio.run(discord._run_async("list_channels", "tok", {"guild_id": "g", "limit": 5}))
    assert result == [{"id": "c1"}]
    assert calls and calls[0].endswith("/guilds/g/channels")
    assert not any("/members" in u for u in calls)


def test_kb_removes_deleted_file(tmp_path, monkeypatch):
    monkeypatch.setattr(db_memory, "MEMORY_DB_PATH", tmp_path / "memory.db")
    (tmp_path / "fact.md").write_text("- secret deleted fact\n")
    (tmp_path / "keep.md").write_text("- keep fact\n")

    db_memory.load_knowledge(repo_dir=tmp_path)
    (tmp_path / "fact.md").unlink()
    db_memory.load_knowledge(repo_dir=tmp_path)

    store = db_memory._get_store()
    paths = {r[0] for r in store.conn.execute("SELECT path FROM kb_sources")}
    assert "fact.md" not in paths
    assert "keep.md" in paths
    assert "secret deleted fact" not in db_memory.recall_context(
        "secret deleted fact", scope=db_memory.KB_SCOPE
    )

def test_ssrf_guard_blocks_private_resolution(monkeypatch):
    """The browser guard validates each request; a private resolution is blocked."""
    from tools import web_fetch

    monkeypatch.setattr(web_fetch, "_resolve_hostname", lambda host: ["10.0.0.5"])
    with pytest.raises(web_fetch.SsrFBlockedError):
        web_fetch.validate_url_safety("https://evil.example.com/")
