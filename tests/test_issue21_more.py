"""Issue #21 findings #3-#5: stream circuit breaker, OAuth denial, subagent tools."""

import dataclasses

import httpx
import pytest

from core import oauth as oauth_mod
from core import subagents
from core.agent import _build_tools_schema
from core.provider import Provider, ProviderPool
from tools.base import ToolResult


# --- helpers ---------------------------------------------------------------

def _stream_fn(action):
    def _call_stream(provider, messages, tools=None, model=None, disable_thinking=False):
        if isinstance(action, BaseException):
            raise action
        yield action
    return _call_stream


def _pool(*providers):
    pool = ProviderPool.__new__(ProviderPool)
    pool.timeout = 10
    pool.providers = list(providers)
    return pool


def _resp(payload, status=200):
    class R:
        def json(self):
            return payload

        def raise_for_status(self):
            if status >= 400:
                raise httpx.HTTPStatusError(
                    str(status),
                    request=httpx.Request("POST", "http://x"),
                    response=httpx.Response(status),
                )
    return R()


def _post_factory(token_responses):
    calls = {"n": 0}

    def post(url, data=None, timeout=None, **kw):
        i = calls["n"]
        calls["n"] += 1
        if i == 0:  # device-code request
            return _resp({
                "device_code": "d",
                "user_code": "uc",
                "verification_uri": "https://x",
                "expires_in": 60,
                "interval": 0,
            })
        return token_responses[i - 1]
    return post


def _tool_call(name, args=None, call_id="call_1"):
    import json
    return {
        "choices": [{
            "message": {
                "content": "",
                "tool_calls": [{
                    "id": call_id,
                    "function": {"name": name, "arguments": json.dumps(args or {})},
                }],
            }
        }]
    }


def _final(text):
    return {"choices": [{"message": {"content": text}}]}


def _ok_dispatch(name, args):
    return ToolResult(success=True, output=f"{name} ok")


# --- #21#3: chat_stream keeps the circuit breaker in sync --------------------

def test_stream_success_records_call_and_resets_failures(monkeypatch):
    prov = Provider(name="p1", base_url="https://api.example.com/v1",
                    api_key="k", model="m", priority=1)
    pool = _pool(prov)

    monkeypatch.setattr(pool, "_call_stream",
                        _stream_fn(httpx.ConnectError("boom")))
    list(pool.chat_stream([{"role": "user", "content": "hi"}]))
    assert prov.failed_calls == 1

    monkeypatch.setattr(pool, "_call_stream",
                        _stream_fn({"type": "chunk", "content": "ok"}))
    list(pool.chat_stream([{"role": "user", "content": "hi"}]))
    assert prov.failed_calls == 0
    assert prov.total_calls == 1

    monkeypatch.setattr(pool, "_call_stream",
                        _stream_fn(httpx.ConnectError("boom")))
    list(pool.chat_stream([{"role": "user", "content": "hi"}]))
    assert prov.failed_calls == 1
    assert prov.exhausted is False


def test_stream_two_failures_exhaust_provider(monkeypatch):
    prov = Provider(name="p1", base_url="https://api.example.com/v1",
                    api_key="k", model="m", priority=1)
    pool = _pool(prov)

    monkeypatch.setattr(pool, "_call_stream",
                        _stream_fn(httpx.ConnectError("boom")))
    list(pool.chat_stream([{"role": "user", "content": "hi"}]))
    assert prov.failed_calls == 1
    assert prov.exhausted is False

    monkeypatch.setattr(pool, "_call_stream",
                        _stream_fn(httpx.ConnectError("boom")))
    list(pool.chat_stream([{"role": "user", "content": "hi"}]))
    assert prov.failed_calls == 2
    assert prov.exhausted is True


# --- #21#4: explicit OAuth denial/expiry is not a transient blip --------------

def test_device_flow_denial_raises_immediately(monkeypatch):
    monkeypatch.setattr(oauth_mod.httpx, "post",
                        _post_factory([_resp({"error": "access_denied"}, status=400)]))
    with pytest.raises(oauth_mod.OAuthError, match="denied"):
        oauth_mod.device_flow("https://device", "https://token", "cid", "scope",
                             open_browser=lambda u: None, poll_interval=0, timeout=0.2)


def test_device_flow_expiry_raises(monkeypatch):
    monkeypatch.setattr(oauth_mod.httpx, "post",
                        _post_factory([_resp({"error": "expired_token"}, status=400)]))
    with pytest.raises(oauth_mod.OAuthError, match="expired"):
        oauth_mod.device_flow("https://device", "https://token", "cid", "scope",
                             open_browser=lambda u: None, poll_interval=0, timeout=0.2)


def test_device_flow_transient_5xx_keeps_polling(monkeypatch):
    monkeypatch.setattr(oauth_mod.httpx, "post",
                        _post_factory([_resp({"foo": "bar"}, status=500)]))
    with pytest.raises(oauth_mod.OAuthError, match="Timed out"):
        oauth_mod.device_flow("https://device", "https://token", "cid", "scope",
                             open_browser=lambda u: None, poll_interval=0, timeout=0.2)


# --- #21#5: subagents with tools=None inherit all; explicit [] gets none ------

def test_run_one_tools_none_inherits_all_and_empty_blocks_all():
    real = {f["function"]["name"] for f in _build_tools_schema([])}
    base = next(d for d in subagents.BUILTIN_DEFS if d.name == "researcher")

    class SpyPool:
        def __init__(self, response):
            self.response = response
            self.tools_seen = []

        def chat_with_retry(self, messages, tools=None, **kw):
            self.tools_seen.append(tools)
            return self.response

    d_all = dataclasses.replace(base, tools=None)
    pool = SpyPool(_final("ok"))
    subagents.run_one(pool, _build_tools_schema([]), _ok_dispatch, d_all, "t")
    passed = pool.tools_seen[0]
    passed_names = {f["function"]["name"] for f in passed} if passed else set()
    assert passed_names == real  # no explicit list -> inherits every tool

    d_none = dataclasses.replace(base, tools=[])
    pool2 = SpyPool(_final("ok"))
    subagents.run_one(pool2, _build_tools_schema([]), _ok_dispatch, d_none, "t")
    assert pool2.tools_seen[0] is None  # explicit empty -> reasoning only