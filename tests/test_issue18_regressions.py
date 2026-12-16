"""Issue #18 regression tests.

- #18#1: Enter no longer grants access to a protected folder (default=False).
- #18#2: installing an MCP item never overwrites personal config; uninstall
  refuses to delete it.
- #18#3: Shopify quantity rejects decimals/bools instead of truncating.
- #18#4: port helpers are IPv6-aware.
- #18#5: market/web fall back to a free port when 7272 is busy.
"""

import json
import socket
import sys

import pytest

import cli
import workspace.manager as wm
import core.marketplace as marketplace
from tools.shopify import _inventory_quantity


class _QuietConsole:
    """Stands in for workspace.manager.console so prompt output stays out of
    test logs (the banner is intended for real users on a TTY)."""

    def print(self, *args, **kwargs):
        pass


def test_request_access_defaults_to_deny(monkeypatch, tmp_path):
    protected = tmp_path / "private"
    manager = wm.WorkspaceManager([str(tmp_path / "allowed")])
    monkeypatch.setattr(wm, "console", _QuietConsole())
    calls = {}

    def fake_ask(question, default=False):
        calls["default"] = default
        return False  # user just presses Enter

    monkeypatch.setattr(wm.Confirm, "ask", fake_ask)
    monkeypatch.setattr(sys, "stdin", type("S", (), {"isatty": lambda self: True})())
    assert manager.request_access(str(protected)) is False
    assert calls["default"] is False
    assert str(protected.resolve()) not in [str(d) for d in manager.allowed]


def test_request_access_explicit_yes_grants(monkeypatch, tmp_path):
    protected = tmp_path / "private2"
    manager = wm.WorkspaceManager([str(tmp_path / "allowed")])
    monkeypatch.setattr(wm, "console", _QuietConsole())
    monkeypatch.setattr(wm.Confirm, "ask", lambda question, default=False: True)
    monkeypatch.setattr(sys, "stdin", type("S", (), {"isatty": lambda self: True})())
    assert manager.request_access(str(protected)) is True
    assert str(protected.resolve()) in [str(d) for d in manager.allowed]


def _prep_mcp(tmp_path, monkeypatch, personal):
    mcp_cfg = tmp_path / "mcp.json"
    state = tmp_path / "state.json"
    mcp_cfg.write_text(json.dumps({"mcpServers": {"filesystem": personal}}))
    monkeypatch.setattr(marketplace, "MCP_CONFIG", mcp_cfg)
    monkeypatch.setattr(marketplace, "_mcp_state_path", lambda: state)
    monkeypatch.setattr(marketplace, "get_item", lambda _id: {
        "id": "filesystem", "kind": "mcp", "config": {"command": "market"},
    })
    return mcp_cfg


def test_mcp_install_preserves_personal_entry(tmp_path, monkeypatch):
    personal = {"command": "personal", "args": []}
    mcp_cfg = _prep_mcp(tmp_path, monkeypatch, personal)
    result = marketplace.install_item("filesystem")
    assert result.get("personal") is True
    assert json.loads(mcp_cfg.read_text())["mcpServers"]["filesystem"] == personal


def test_mcp_uninstall_does_not_delete_personal_entry(tmp_path, monkeypatch):
    personal = {"command": "personal", "args": []}
    mcp_cfg = _prep_mcp(tmp_path, monkeypatch, personal)
    with pytest.raises(marketplace.MarketplaceError):
        marketplace.uninstall_item("filesystem")
    assert json.loads(mcp_cfg.read_text())["mcpServers"]["filesystem"] == personal


@pytest.mark.parametrize("bad", [1.9, True, False, "1.9", None])
def test_inventory_quantity_rejects_non_integers(bad):
    with pytest.raises(ValueError):
        _inventory_quantity(bad)


@pytest.mark.parametrize("good,expected", [(3, 3), ("3", 3), (3.0, 3), (0, 0)])
def test_inventory_quantity_accepts_integers(good, expected):
    assert _inventory_quantity(good) == expected


def test_socket_family_uses_ipv6_for_ipv6_host():
    assert cli._socket_for("::").family == socket.AF_INET6
    assert cli._socket_for("127.0.0.1").family == socket.AF_INET


def test_resolve_port_falls_back_when_7272_busy():
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 7272))
    blocker.listen(1)
    try:
        port = cli._resolve_port("127.0.0.1", 7272)
        assert port != 7272
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", port))
        finally:
            s.close()
    finally:
        blocker.close()