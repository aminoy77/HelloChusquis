"""Runtime lifecycle helpers for interfaces that host a HelloChusquis agent.

The terminal client intentionally guides a first-time user through setup. HTTP
interfaces must not do that at import time: a process supervisor cannot answer
interactive prompts. ``AgentRuntime`` therefore exposes explicit readiness,
keeps the process alive before setup, and owns request-session agent instances
so that one user's conversation never becomes another user's context.
"""

from __future__ import annotations

from collections import OrderedDict
import logging
import threading
from typing import Callable, Optional

from core.agent import Agent
from core.identity import Role
from core.setup import ensure_config

logger = logging.getLogger(__name__)


class AgentNotReadyError(RuntimeError):
    """Raised when an HTTP request needs an agent that is not configured."""


class AgentCapacityError(RuntimeError):
    """Raised when every cached session is busy and no slot can be freed."""


class SessionBusyError(RuntimeError):
    """Raised when the requested session is already processing a turn."""


# Backward-compatible name used by older handlers and tests.
AgentBusyError = AgentCapacityError

# Static, actionable first-run guidance for HTTP surfaces. Never interpolate
# internal exception details into it (see tests/test_http_error_sanitization.py).
NOT_READY_DETAIL = (
    "Agent runtime is not ready: no provider configuration found. "
    "Run 'hellochusquis setup' on the server (or 'hellochusquis --quick'), "
    "then retry."
)


class AgentRuntime:
    """Own configured agents with bounded, request-session isolation.

    Each session receives a distinct agent with independent in-memory history,
    loop detection, and pending tool results. The configured number of cached
    sessions is bounded with LRU eviction so a public process cannot grow
    without limit solely through new session identifiers.
    """

    def __init__(
        self,
        config_loader: Callable[..., dict] = ensure_config,
        agent_factory: Callable[..., Agent] = Agent,
        max_sessions: int = 32,
        require_approval: bool = True,
    ) -> None:
        if max_sessions < 1:
            raise ValueError("max_sessions must be at least 1")
        self._config_loader = config_loader
        self._agent_factory = agent_factory
        self._max_sessions = max_sessions
        self._require_approval = require_approval
        self._lock = threading.RLock()
        self._config: Optional[dict] = None
        self._agent: Optional[Agent] = None
        self._session_agents: OrderedDict[str, Agent] = OrderedDict()
        self._error: Optional[str] = None
        self.refresh()

    def refresh(self) -> bool:
        """Reload configuration non-interactively and invalidate old sessions."""
        with self._lock:
            stale_agents = [agent for agent in [self._agent, *self._session_agents.values()] if agent]
            # Never dispose an agent that is mid-turn: that would drop its
            # history/approvals while the request still holds the turn lock.
            # Refuse the reload instead of cancelling active work.
            busy = [
                agent for agent in stale_agents
                if getattr(getattr(agent, "_turn_lock", None), "locked", lambda: False)()
            ]
            if busy:
                logger.warning(
                    "Runtime reload refused: %d agent(s) have an active turn", len(busy)
                )
                return False
            self._session_agents.clear()
            self._agent = None
            try:
                config = self._config_loader(interactive=False)
                agent = self._new_agent(config)
                self._config = config
                self._agent = agent
                self._error = None
                logger.info("Agent runtime initialized")
                return True
            except Exception as exc:  # Keep HTTP service alive for recovery.
                self._config = None
                self._error = str(exc)
                logger.warning("Agent runtime is not ready: %s", exc)
                return False
            finally:
                for stale_agent in stale_agents:
                    self._dispose_agent(stale_agent)

    @property
    def is_ready(self) -> bool:
        """Whether an initialized agent is currently available."""
        with self._lock:
            return self._agent is not None

    @property
    def error(self) -> Optional[str]:
        """A non-sensitive description of the latest initialization failure."""
        with self._lock:
            return self._error

    @property
    def session_count(self) -> int:
        """Number of non-default in-memory sessions currently retained."""
        with self._lock:
            return len(self._session_agents)

    def get(self, session_id: Optional[str] = None, role: Optional[Role] = None) -> Agent:
        """Return the default or a session-isolated agent.

        The default agent is kept for backward-compatible callers that do not
        have a session concept (for example health inspection). HTTP chat
        handlers should always supply a validated session identifier.
        """
        with self._lock:
            if self._agent is None:
                detail = self._error or "No provider configuration is available."
                raise AgentNotReadyError(
                    "HelloChusquis is not configured. Run 'hellochusquis setup' and retry. "
                    f"Details: {detail}"
                )
            if not session_id:
                return self._agent

            cached = self._session_agents.pop(session_id, None)
            if cached is not None:
                self._session_agents[session_id] = cached
                if role is not None:
                    cached.role = role
                return cached

            # Tests and integrations may inject a ready base agent without a
            # reloadable config. In that case retain backward compatibility.
            if self._config is None:
                return self._agent

            agent = self._new_agent(self._config, session_key=session_id, role=role)
            self._session_agents[session_id] = agent
            if len(self._session_agents) > self._max_sessions:
                # Audit #14: never evict an agent mid-turn — dispose wipes
                # its history/approvals while run() still holds _turn_lock.
                # The freshly created session is never a victim: evicting it
                # would hand the caller an agent that is disposed right away
                # and let a second agent serve the same session.
                evictable = [
                    (sid, a) for sid, a in self._session_agents.items()
                    if sid != session_id
                    and not getattr(getattr(a, "_turn_lock", None), "locked", lambda: False)()
                ]
                if evictable:
                    evicted_session, evicted_agent = evictable[0]
                    self._session_agents.pop(evicted_session, None)
                    self._dispose_agent(evicted_agent)
                    logger.info("Evicted inactive agent session %s", evicted_session)
                else:
                    # Every other session is mid-turn: refuse the new session
                    # explicitly instead of breaking turn isolation.
                    self._session_agents.pop(session_id, None)
                    self._dispose_agent(agent)
                    raise AgentCapacityError(
                        "All agent sessions are busy. Retry in a moment."
                    )
            return agent

    def get_for_turn(self, session_id: str, role: Optional[Role] = None) -> Agent:
        """Return a session agent whose turn lock is already held.

        Taking the lock under the runtime lock closes the window where the
        agent is handed out, evicted, and replaced by a second agent for the
        same session — two agents for one session run turns unserialized.
        """
        with self._lock:
            agent = self.get(session_id=session_id, role=role)
            if not agent.try_acquire_turn():
                raise SessionBusyError(
                    "This conversation is already processing another request"
                )
            return agent

    @staticmethod
    def _dispose_agent(agent: Agent) -> None:
        """Release optional persistent resources without making eviction fail."""
        dispose = getattr(agent, "dispose_session", None)
        if callable(dispose):
            try:
                dispose()
            except Exception as exc:
                logger.warning("Failed to dispose an evicted agent session: %s", exc)

    def _new_agent(
        self,
        config: dict,
        session_key: str | None = None,
        role: Optional[Role] = None,
    ) -> Agent:
        """Construct an agent with the runtime's approval policy, identity and role."""
        return self._agent_factory(
            config,
            require_approval=self._require_approval,
            session_key=session_key,
            role=role,
        )

    def provider_status(self) -> list[dict]:
        """Return provider status without failing a health endpoint."""
        with self._lock:
            if self._agent is None:
                return []
            return self._agent.pool.status()

    def readiness(self) -> dict:
        """Return machine-readable readiness information for HTTP endpoints."""
        with self._lock:
            if self._agent is None:
                return {"ready": False, "error": self._error or "Agent is not configured"}
            providers = self._agent.pool.status()
            return {
                "ready": any(provider.get("status") == "ready" for provider in providers),
                "providers": providers,
            }
