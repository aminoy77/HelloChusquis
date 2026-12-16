"""Issue #26 regression tests.

- #26#1: variable command expansion (`cmd=rm; "$cmd" -rf ...`) is blocked.
- #26#2: concurrent owner revocations can't leave 0 owners (BEGIN IMMEDIATE).
- #26#3: integrations slice responses `[:2000]`, not `[2000]`.
- #26#4: Docker schema matches the dispatcher's implemented actions.
- #26#5: failed executions are recorded as FAILED, not EXECUTED.
"""

import asyncio
import pathlib
import threading

import pytest

from core.security_evaluator import evaluate_command_safety, variable_command_expansion
from core.identity import IdentityStore, Role, IdentityError

EXAMPLE = 'cmd=rm; "$cmd" -rf --no-preserve-root /'


def test_variable_command_expansion_blocks_indirection():
    assert evaluate_command_safety(EXAMPLE)["safe"] is False
    assert "variable" in evaluate_command_safety(EXAMPLE)["reason"].lower()
    assert evaluate_command_safety("ls -la")["safe"] is True
    assert variable_command_expansion(EXAMPLE) is not None


def test_identity_concurrent_revoke_keeps_one_owner(tmp_path):
    db = tmp_path / "id.db"
    store = IdentityStore(db)
    store.create("alice", Role.OWNER)
    store.create("bob", Role.OWNER)
    store.close()

    s1 = IdentityStore(db)
    s2 = IdentityStore(db)
    results = {}
    barrier = threading.Barrier(2)

    def revoke(s, name):
        barrier.wait()
        try:
            s.revoke(name)
            results[name] = "ok"
        except IdentityError:
            results[name] = "error"

    t1 = threading.Thread(target=revoke, args=(s1, "alice"))
    t2 = threading.Thread(target=revoke, args=(s2, "bob"))
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert sorted(results.values()) == ["error", "ok"]

    check = IdentityStore(db)
    assert check._active_owner_count() >= 1
    check.close()
    s1.close()
    s2.close()


@pytest.mark.parametrize(
    "mod,action,underlying",
    [
        ("tools.datadog", "send_metric", "send_metric"),
        ("tools.datadog", "get_metrics", "get_metrics"),
        ("tools.vercel", "deploy", "deploy"),
        ("tools.vercel", "get_deployments", "get_deployments"),
        ("tools.pagerduty", "create_incident", "create_incident"),
        ("tools.pagerduty", "list_incidents", "list_incidents"),
    ],
)
def test_integration_responses_are_sliced_not_indexed(monkeypatch, mod, action, underlying):
    import importlib

    m = importlib.import_module(mod)

    async def long(*a, **k):
        return "X" * 3000

    monkeypatch.setattr(m, underlying, long)
    assert len(asyncio.run(m._run_async(action, "key", {}))) == 2000

    async def short(*a, **k):
        return "ok"

    monkeypatch.setattr(m, underlying, short)
    assert asyncio.run(m._run_async(action, "key", {})) == "ok"


def test_docker_schema_matches_dispatcher(monkeypatch):
    import tools.docker as docker

    # The dispatcher must handle every action it advertises (no "Unknown action").
    monkeypatch.setattr(docker, "_sync_request", lambda method, url, **kw: {"ok": 1})
    for action in ("list_containers", "create_container", "start_container",
                   "stop_container", "remove_container"):
        out = docker.run(action=action, image="img", name="n", container_id="cid")
        assert "Unknown action" not in out, out

    # The advertised enum no longer contains unsupported actions.
    src = pathlib.Path("core/agent.py").read_text()
    assert '"list_containers", "create_container", "start_container", "stop_container", "remove_container"' in src
    assert '"list_images"' not in src.split('"docker"')[1].split('"description"')[0]


def test_approval_complete_execution_records_failure():
    from core.approvals import ApprovalManager, ApprovalRequest, ApprovalStatus

    m = ApprovalManager()
    req = ApprovalRequest(
        id="r1", tool_name="rm", tool_args={}, status=ApprovalStatus.EXECUTING,
        reason="r", created_at="2026-01-01T00:00:00Z", expires_at="2026-01-01T00:10:00Z",
    )
    m._requests["r1"] = req
    failed = m.complete_execution("r1", success=False, summary="boom")
    assert failed.status is ApprovalStatus.FAILED

    req2 = ApprovalRequest(
        id="r2", tool_name="rm", tool_args={}, status=ApprovalStatus.EXECUTING,
        reason="r", created_at="2026-01-01T00:00:00Z", expires_at="2026-01-01T00:10:00Z",
    )
    m._requests["r2"] = req2
    ok = m.complete_execution("r2", success=True, summary="done")
    assert ok.status is ApprovalStatus.EXECUTED