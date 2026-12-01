"""Hugging Face dataset discovery and row search, with token kept out of output."""

import os
import unittest
from unittest.mock import patch

from tools import hf_search


class _Response:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class TestHFSearch(unittest.TestCase):
    def test_token_read_from_env_not_returned(self):
        with patch.dict(os.environ, {"HF_TOKEN": "hf_secret"}):
            self.assertEqual(hf_search._token(), "hf_secret")
        tool = hf_search.HFSearchTool()
        result = tool.run(query="docs", dataset="owner/private", _get=lambda *a, **k: _Response({"rows": []}))
        self.assertNotIn("hf_secret", result.output + result.error)

    def test_dataset_discovery(self):
        payload = [{"id": "rajpurkar/squad", "description": "Reading comprehension", "downloads": 100}]
        def fake_get(url, **kwargs):
            self.assertIn("api/datasets", url)
            return _Response(payload)
        result = hf_search.HFSearchTool().run(query="squad", _get=fake_get)
        self.assertTrue(result.success)
        self.assertIn("rajpurkar/squad", result.output)

    def test_row_search_filters_and_truncates(self):
        payload = {"rows": [
            {"row": {"context": "benzene is aromatic", "question": "what is benzene?"}},
            {"row": {"context": "unrelated text", "question": "nope"}},
        ]}
        result = hf_search.HFSearchTool().run(
            query="benzene", dataset="rajpurkar/squad", config="plain_text", split="train",
            _get=lambda *a, **k: _Response(payload),
        )
        self.assertTrue(result.success)
        self.assertIn("benzene is aromatic", result.output)
        self.assertNotIn("unrelated text", result.output)

    def test_error_is_reported(self):
        result = hf_search.HFSearchTool().run(
            query="x", dataset="owner/private", _get=lambda *a, **k: _Response({}, status=401)
        )
        self.assertFalse(result.success)
        self.assertIn("401", result.error)


if __name__ == "__main__":
    unittest.main()
