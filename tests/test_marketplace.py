"""Tests for the local skill/plugin/MCP marketplace."""

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import core.marketplace as marketplace

class MarketplaceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / ".hellochusquis"
        patches = [
            patch.object(marketplace, "DEFAULT_HOME", self.home),
            patch.object(marketplace, "SKILLS_DIR", self.home / "skills"),
            patch.object(marketplace, "PLUGINS_DIR", self.home / "plugins"),
            patch.object(marketplace, "MCP_CONFIG", self.home / "mcp.json"),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def test_catalog_has_supported_items(self):
        items = marketplace.load_catalog()
        self.assertEqual({"skill", "plugin", "mcp"}, {item["kind"] for item in items})

    def test_install_and_uninstall_skill(self):
        marketplace.install_item("caveman")
        item = marketplace.get_item("caveman")
        self.assertTrue(marketplace.is_installed(item))
        marketplace.uninstall_item("caveman")
        self.assertFalse(marketplace.is_installed(item))

    def test_install_and_uninstall_plugin(self):
        marketplace.install_item("slack")
        item = marketplace.get_item("slack")
        self.assertTrue(marketplace.is_installed(item))
        marketplace.uninstall_item("slack")
        self.assertFalse(marketplace.is_installed(item))

    def test_reject_unknown_item(self):
        with self.assertRaises(marketplace.MarketplaceError):
            marketplace.install_item("../bad")

    def test_mcp_install_does_not_overwrite_personal_entry(self):
        self.home.mkdir(parents=True, exist_ok=True)
        personal = {"command": "personal-server", "args": ["--personal"]}
        marketplace.MCP_CONFIG.write_text(
            json.dumps({"mcpServers": {"filesystem": personal}}), encoding="utf-8"
        )

        result = marketplace.install_item("filesystem")
        self.assertTrue(result.get("personal"))
        after = json.loads(marketplace.MCP_CONFIG.read_text())["mcpServers"]["filesystem"]
        self.assertEqual(after, personal)

        with self.assertRaises(marketplace.MarketplaceError):
            marketplace.uninstall_item("filesystem")
        self.assertEqual(
            json.loads(marketplace.MCP_CONFIG.read_text())["mcpServers"]["filesystem"], personal
        )

    def test_mcp_install_and_uninstall_fresh(self):
        self.home.mkdir(parents=True, exist_ok=True)
        marketplace.install_item("filesystem")
        item = marketplace.get_item("filesystem")
        self.assertTrue(marketplace.is_installed(item))
        marketplace.uninstall_item("filesystem")
        self.assertFalse(marketplace.is_installed(item))

    def test_mcp_uninstall_refuses_to_delete_unmanaged_entry(self):
        self.home.mkdir(parents=True, exist_ok=True)
        personal = {"command": "personal-server"}
        marketplace.MCP_CONFIG.write_text(
            json.dumps({"mcpServers": {"git": personal}}), encoding="utf-8"
        )
        with self.assertRaises(marketplace.MarketplaceError):
            marketplace.uninstall_item("git")
        self.assertEqual(
            json.loads(marketplace.MCP_CONFIG.read_text())["mcpServers"]["git"], personal
        )

    def test_concurrent_mcp_installs_both_persist(self):
        ids = ["filesystem", "git"]
        barrier = threading.Barrier(len(ids))
        errors: list[Exception] = []

        def worker(item_id: str) -> None:
            try:
                barrier.wait(timeout=5)
                marketplace.install_item(item_id)
            except Exception as exc:  # pragma: no cover - failure path
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in ids]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        self.assertEqual(errors, [])
        servers = json.loads(marketplace.MCP_CONFIG.read_text())["mcpServers"]
        self.assertEqual(set(servers), set(ids))


if __name__ == "__main__":
    unittest.main()
