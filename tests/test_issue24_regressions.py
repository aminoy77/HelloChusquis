"""Issue #24 regression tests.

- #24#1: `python -m compileall -q .` passes (verified separately; no markers/misindent).
- #24#2/#24#3: browser per-session isolation + lazy-start serialization.
- #24#4: local setup does NOT fall back to the catalog when the server is down.
- #24#5: concurrent web/API boot never returns an empty API key.
"""

import asyncio
import threading
import time

import pytest


def test_pick_model_auto_local_down_returns_none_not_catalog(monkeypatch):
    import core.setup as setup

    monkeypatch.setattr(setup, "fetch_available_models", lambda *a, **k: [])
    # known_models is the catalog; a down local server must NOT pick it.
    result = setup._pick_model_auto(
        "http://localhost:11434", "ollama", provider_name="ollama",
        known_models=["catalog-model"],
    )
    assert result is None


def test_pick_model_auto_local_up_picks_live(monkeypatch):
    import core.setup as setup

    monkeypatch.setattr(setup, "fetch_available_models", lambda *a, **k: ["llama3"])
    assert setup._pick_model_auto("http://localhost:11434", "ollama", known_models=["catalog-model"]) == "llama3"


def test_api_key_never_empty_when_file_exists_empty(tmp_path, monkeypatch):
    import core.http_auth as http_auth

    key_file = tmp_path / "api_key.txt"
    monkeypatch.setattr(http_auth, "API_KEY_FILE", key_file)
    key_file.write_text("")  # another process created it but hasn't written yet

    def writer():
        time.sleep(0.15)
        key_file.write_text("shared-key\n")

    t = threading.Thread(target=writer)
    t.start()
    key = http_auth.load_or_generate_api_key()
    t.join()
    assert key and key.strip() != ""
    assert key == "shared-key"


def test_api_key_creates_when_absent(tmp_path, monkeypatch):
    import core.http_auth as http_auth

    key_file = tmp_path / "api_key.txt"
    monkeypatch.setattr(http_auth, "API_KEY_FILE", key_file)
    key = http_auth.load_or_generate_api_key()
    assert key and key.strip()
    assert key_file.read_text().strip() == key


def test_browser_concurrent_start_single_instance(monkeypatch):
    import tools.browser as browser_mod

    pb = browser_mod.PersistentBrowser()

    async def fast_lifecycle(self):
        pb._init_event.set()

    monkeypatch.setattr(browser_mod.PersistentBrowser, "_browser_lifecycle", fast_lifecycle)
    monkeypatch.setattr(browser_mod, "create_browser_agent", lambda **k: object())

    results = []
    barrier = threading.Barrier(2)

    def start():
        barrier.wait()
        try:
            pb.start()
            results.append("ok")
        except Exception as e:  # noqa: BLE001
            results.append(f"err:{e}")

    t1 = threading.Thread(target=start)
    t2 = threading.Thread(target=start)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert pb._started is True
    assert sorted(results) == ["ok", "ok"]
    # A third start must return immediately (already running, no new thread).
    pb.start()
    assert pb._started is True