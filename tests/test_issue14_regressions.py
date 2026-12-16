"""Issue #14 regression tests.

- #14#1: LaunchDarkly flag mutations require approval.
- #14#2: non-object JSON tool args don't abort the turn.
- #14#3/#4: the Mongo/Supabase schemas match the dispatchers' real actions.
- #14#5: the KB file walk invalidates when a file is added under a subdir.
"""

import pytest

from core.agent import _build_tools_schema, _parse_tool_args
from core.approvals import approval_reason
from core.db_memory import _KB_WALK, _walk_kb_dir
import tools.mongodb as mongo
import tools.supabase as supabase


def _schema_actions(name):
    for tool in _build_tools_schema([]):
        if tool["function"]["name"] == name:
            return tool["function"]["parameters"]["properties"]["action"]["enum"]
    return None


def _available_actions(fn, **kwargs):
    out = fn("definitely_not_an_action", **kwargs)
    if "Available:" in out:
        return {a.strip() for a in out.split("Available:", 1)[1].split(",")}
    return set()


def test_mongodb_schema_matches_dispatcher_actions():
    assert set(_schema_actions("mongodb")) == _available_actions(
        mongo.run, mongo_uri="https://api.example.com"
    )


def test_supabase_schema_matches_dispatcher_actions():
    assert set(_schema_actions("supabase")) == _available_actions(
        supabase.run, api_key="k"
    )


@pytest.mark.parametrize("raw", ["[]", "null", '"x"', "123", "not json"])
def test_parse_tool_args_non_object_returns_empty(raw):
    assert _parse_tool_args(raw, "t") == {}


def test_parse_tool_args_object_preserved():
    assert _parse_tool_args('{"a": 1}', "t") == {"a": 1}


def test_launchdarkly_toggle_needs_approval():
    assert approval_reason(
        "launchdarkly", {"action": "toggle_flag", "flag": "production", "state": False}
    ) is not None
    assert approval_reason("launchdarkly", {"action": "list_flags"}) is None


def test_kb_walk_invalidates_on_subdir_file(tmp_path):
    root = tmp_path / "knowledge"
    (root / "sub").mkdir(parents=True)
    (root / "a.md").write_text("- existing\n")
    (root / "sub" / "b.md").write_text("- nested\n")
    _KB_WALK.clear()

    first = {rel for rel, _ in _walk_kb_dir(root)}
    assert "a.md" in first and "sub/b.md" in first

    # Add a file under the existing subdir (root mtime may not change).
    (root / "sub" / "c.md").write_text("- new\n")
    second = {rel for rel, _ in _walk_kb_dir(root)}
    assert "sub/c.md" in second