"""HTTP regression tests for session-mutating operations during active turns.

The two HTTP surfaces gate mutations differently, so each is exercised through
its real seam:

* ``web/server.py`` resolves the agent with ``_require_agent`` and then calls
  ``agent.try_acquire_turn()`` inline, returning 409 when the turn is held.
* ``api/main.py`` resolves it with ``_require_turn_agent`` -> ``runtime.get_for_turn``,
  which raises ``SessionBusyError`` (mapped to 409) when the session is busy.

Both must reject a mutating request during an active turn without touching state,
and must own + release the turn when idle.
"""

import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from api import main as api_main
from core.runtime import SessionBusyError
from web import server as web_server


class _SessionMutationAgent:
    def __init__(self, turn_available=True):
        self.turn_available = turn_available
        self.clear_calls = 0
        self.approval_calls = 0
        self.releases = 0

    def try_acquire_turn(self):
        if not self.turn_available:
            return False
        self.turn_available = False
        return True

    def release_turn(self):
        self.turn_available = True
        self.releases += 1

    def clear_conversation(self):
        self.clear_calls += 1
        return {"cancelled_approvals": 0}

    def decide_approval(self, _request_id, _approved):
        self.approval_calls += 1
        return {"id": "approval-id", "status": "rejected"}


class TestSessionMutationSerialization(unittest.TestCase):
    @staticmethod
    def _headers(module):
        return {
            "Authorization": f"Bearer {module.REQUIRED_API_KEY}",
            "X-HelloChusquis-Session": "session-mutation",
        }

    # ---- web surface: _require_agent + agent.try_acquire_turn ----

    def test_web_clear_is_rejected_without_mutation_during_active_turn(self):
        agent = _SessionMutationAgent(turn_available=False)
        with patch.object(web_server, "_require_agent", return_value=agent):
            response = TestClient(web_server.app).post(
                "/clear", headers=self._headers(web_server)
            )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(agent.clear_calls, 0)
        self.assertEqual(agent.releases, 0)

    def test_web_clear_owns_and_releases_turn_when_idle(self):
        agent = _SessionMutationAgent()
        with patch.object(web_server, "_require_agent", return_value=agent):
            response = TestClient(web_server.app).post(
                "/clear", headers=self._headers(web_server)
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(agent.clear_calls, 1)
        self.assertEqual(agent.releases, 1)
        self.assertTrue(agent.turn_available)

    def test_web_rejected_approval_is_rejected_without_mutation_during_active_turn(self):
        agent = _SessionMutationAgent(turn_available=False)
        with patch.object(web_server, "_require_agent", return_value=agent):
            response = TestClient(web_server.app).post(
                "/approvals/approval-id",
                json={"approve": False},
                headers=self._headers(web_server),
            )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(agent.approval_calls, 0)
        self.assertEqual(agent.releases, 0)

    def test_web_chat_clear_is_rejected_without_mutation_during_active_turn(self):
        for path in ("/chat", "/chat/stream"):
            agent = _SessionMutationAgent(turn_available=False)
            with patch.object(web_server, "_require_agent", return_value=agent):
                response = TestClient(web_server.app).post(
                    path,
                    json={"message": "/clear"},
                    headers=self._headers(web_server),
                )

            self.assertEqual(response.status_code, 409)
            self.assertEqual(agent.clear_calls, 0)
            self.assertEqual(agent.releases, 0)

    def test_web_chat_clear_owns_and_releases_turn_when_idle(self):
        agent = _SessionMutationAgent()
        with patch.object(web_server, "_require_agent", return_value=agent):
            response = TestClient(web_server.app).post(
                "/chat",
                json={"message": "/clear"},
                headers=self._headers(web_server),
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(agent.clear_calls, 1)
        self.assertEqual(agent.releases, 1)
        self.assertTrue(agent.turn_available)

    # ---- api surface: _require_turn_agent -> runtime.get_for_turn ----

    def test_api_clear_is_rejected_without_mutation_during_active_turn(self):
        agent = _SessionMutationAgent()
        with patch.object(
            api_main.runtime, "get_for_turn", side_effect=SessionBusyError("busy")
        ):
            response = TestClient(api_main.app).post(
                "/clear", headers=self._headers(api_main)
            )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(agent.clear_calls, 0)

    def test_api_clear_owns_and_releases_turn_when_idle(self):
        agent = _SessionMutationAgent()
        with patch.object(api_main.runtime, "get_for_turn", return_value=agent):
            response = TestClient(api_main.app).post(
                "/clear", headers=self._headers(api_main)
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(agent.clear_calls, 1)
        self.assertEqual(agent.releases, 1)

    def test_api_rejected_approval_is_rejected_without_mutation_during_active_turn(self):
        agent = _SessionMutationAgent()
        with patch.object(
            api_main.runtime, "get_for_turn", side_effect=SessionBusyError("busy")
        ):
            response = TestClient(api_main.app).post(
                "/approvals/approval-id",
                json={"approve": False},
                headers=self._headers(api_main),
            )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(agent.approval_calls, 0)


if __name__ == "__main__":
    unittest.main()
