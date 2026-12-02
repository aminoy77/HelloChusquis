from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Literal
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator
import uvicorn
import json
import re
from core.identity import (
    IdentityError,
    Permission,
    Principal,
    default_store,
    parse_role,
)
<<<<<<< Updated upstream
from core.runtime import (
    AgentBusyError,
    AgentCapacityError,
    AgentNotReadyError,
    AgentRuntime,
    SessionBusyError,
)
=======
from core.runtime import AgentBusyError, AgentNotReadyError, AgentRuntime
>>>>>>> Stashed changes
from tools.browser import browser_control_prompt
from core.http_auth import (
    AuthMiddleware,
    SecurityHeadersMiddleware,
    current_principal as _shared_current_principal,
    load_or_generate_api_key,
    require_permission as _shared_require_permission,
)
from core.http_limits import RequestBodyLimitMiddleware
from core.rate_limiter import RateLimiter
from core.version import __version__
from core.logger import get_logger

logger = get_logger("api")

REQUIRED_API_KEY = load_or_generate_api_key()
AUTH_ENABLED = True  # Always enabled


def authenticate(token: str) -> Principal | None:
    """Resolve a bearer token to a principal, or ``None`` when unknown."""
    from core.http_auth import authenticate as shared_authenticate

    return shared_authenticate(token, REQUIRED_API_KEY)


def current_principal(request: Request) -> Principal:
    """Return the principal attached by the auth middleware."""
    return _shared_current_principal(request, REQUIRED_API_KEY, AUTH_ENABLED)


def require_permission(request: Request, permission: Permission) -> Principal:
    """Authorize the caller for one operation, or fail with 403."""
    return _shared_require_permission(request, permission, REQUIRED_API_KEY, AUTH_ENABLED)


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    """Stop rate-limiter cleanup threads when the server stops."""
    yield
    for limiter in _ALL_LIMITERS:
        limiter.close()


app = FastAPI(title="HelloChusquis API", version=__version__, lifespan=_lifespan)
app.add_middleware(RequestBodyLimitMiddleware)
app.add_middleware(AuthMiddleware, required_api_key=REQUIRED_API_KEY, auth_enabled=AUTH_ENABLED,
                   public_get_paths=("/", "/health", "/health/live", "/health/ready"))
app.add_middleware(SecurityHeadersMiddleware)

# Rate limiters: /chat = 30/min, /feedback = 10/min, /runtime/reload = 3/min.
_chat_limiter = RateLimiter(requests_per_minute=30)
_feedback_limiter = RateLimiter(requests_per_minute=10)
_reload_limiter = RateLimiter(requests_per_minute=3)
_users_limiter = RateLimiter(requests_per_minute=10)
_models_limiter = RateLimiter(requests_per_minute=30)
_ALL_LIMITERS = (
    _chat_limiter, _feedback_limiter, _reload_limiter,
    _users_limiter, _models_limiter,
)


def _get_client_ip(request: Request) -> str:
    client = getattr(request, "client", None)
    return client.host if client else "unknown"


def _require_administrative_rate_limit(limiter: RateLimiter, request: Request, route: str) -> None:
    """Reject excessive costly administrative operations from one client."""
    ip = _get_client_ip(request)
    if limiter.is_allowed(ip):
        return
    retry_after = max(1, int(limiter.get_retry_after(ip) + 0.999))
    logger.warning("Rate limit exceeded on %s from %s", route, ip)
    raise HTTPException(
        status_code=429,
        detail="Too many administrative requests",
        headers={"Retry-After": str(retry_after)},
    )

# The API stays live even before first-time setup. Endpoints that need an
# agent return a clear 503 until the user runs `hellochusquis setup`.
runtime = AgentRuntime()


_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _session_id(request: Request) -> str:
    """Return the explicit session required by stateful HTTP operations."""
    supplied = request.headers.get("x-hellochusquis-session", "").strip()
    if not supplied:
        raise HTTPException(
            status_code=400,
            detail="X-HelloChusquis-Session header is required for stateful operations",
        )
    if not _SESSION_ID_RE.fullmatch(supplied):
        raise HTTPException(status_code=400, detail="Invalid X-HelloChusquis-Session header")
    return supplied


def _require_agent(http_request: Request | None = None):
    try:
        if http_request is None:
            return runtime.get()
        principal = current_principal(http_request)
        # Namespacing the session by principal makes another identity's session
        # id resolve to a new empty session instead of somebody else's context.
        scoped_session_id = f"api:{principal.id}:{_session_id(http_request)}"
        return runtime.get(session_id=scoped_session_id, role=principal.role)
    except AgentNotReadyError as exc:
        logger.warning("Agent runtime requested before ready: %s", exc)
        raise HTTPException(status_code=503, detail="Agent runtime is not ready. Complete setup and retry.") from exc
    except AgentBusyError as exc:
        logger.warning("Agent sessions exhausted: %s", exc)
        raise HTTPException(status_code=503, detail="All agent sessions are busy. Retry shortly.") from exc


def _require_turn_agent(http_request: Request):
    """Return the session agent with its turn lock already held."""
    principal = current_principal(http_request)
    scoped_session_id = f"api:{principal.id}:{_session_id(http_request)}"
    try:
        return runtime.get_for_turn(scoped_session_id, role=principal.role)
    except AgentNotReadyError as exc:
        logger.warning("Agent runtime requested before ready: %s", exc)
        raise HTTPException(status_code=503, detail="Agent runtime is not ready. Complete setup and retry.") from exc
    except AgentCapacityError as exc:
        logger.warning("Agent session capacity exhausted: %s", exc)
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except SessionBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


class ChatRequest(BaseModel):
    message: str
    stream: bool = True
    provider: str | None = Field(default=None, max_length=200)
    model: str | None = Field(default=None, max_length=256)

    @field_validator("message")
    @classmethod
    def validate_message(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Message cannot be empty")
        if len(v) > 20000:
            raise ValueError("Message exceeds maximum length of 20000 characters")
        if v.startswith("/browser-control"):
            task = v[len("/browser-control"):].strip()
            v = browser_control_prompt(task) if task else "Uso: /browser-control <tarea>"
        return v


class FeedbackRequest(BaseModel):
    type: Literal["positive", "negative"]
    context: str = ""

    @field_validator("context")
    @classmethod
    def validate_context(cls, value: str) -> str:
        value = value.strip()
        if len(value) > 500:
            raise ValueError("Feedback context exceeds maximum length of 500 characters")
        return value


class ApprovalDecisionRequest(BaseModel):
    approve: bool


class CreateUserRequest(BaseModel):
    name: str
    role: str = "operator"


@app.get("/")
def root():
    return {"name": "HelloChusquis", "version": __version__, "status": "running"}


@app.get("/health")
def health_check():
    providers = runtime.provider_status()
    ready = sum(1 for provider in providers if provider["status"] == "ready")
    return {
        "status": "ok",
        "version": __version__,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "providers": {"total": len(providers), "ready": ready},
        "agent_ready": runtime.is_ready,
    }


@app.get("/health/ready")
def readiness_probe():
    readiness = runtime.readiness()
    if not readiness["ready"]:
        logger.warning("Readiness probe failed: %s", readiness.get("error", "unknown error"))
        raise HTTPException(status_code=503, detail="No providers are ready")
    providers = readiness["providers"]
    ready = sum(1 for provider in providers if provider["status"] == "ready")
    return {"status": "ok", "ready_providers": ready}


@app.get("/health/live")
def liveness_probe():
    return {"status": "ok"}


@app.get("/status")
def get_status(http_request: Request):
    require_permission(http_request, Permission.READ_STATE)
    if not runtime.is_ready:
        return {
            "agent_ready": False,
            "active_sessions": 0,
            "providers": [],
            "plugins": [],
            "error": "Runtime unavailable",
        }
    agent = _require_agent(http_request)
    try:
        import core.db_memory as db_memory
        # Memory is partitioned per session: never expose another identity's
        # (or the local CLI's) summary through a shared HTTP endpoint.
        scope = agent.memory_scope
        summary = db_memory.load_summary(scope=scope)
        sessions = db_memory._get_store().get_session_count(scope=scope)
    except Exception:
        summary, sessions = "", 0
    return {
        "agent_ready": True,
        "active_sessions": runtime.session_count,
        "providers": agent.pool.status(),
        "plugins": [plugin["name"] for plugin in agent.plugins],
        "memory": {"sessions": sessions, "summary": summary[:200] if summary else ""},
    }


@app.get("/market/items")
def market_items(http_request: Request, kind: str = ""):
    from core.marketplace import MarketplaceError, is_installed, list_items

    require_permission(http_request, Permission.MANAGE_RUNTIME)
    try:
        return {
            "items": [
                {**item, "installed": is_installed(item)}
                for item in list_items(kind)
            ]
        }
    except MarketplaceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/market/items/{item_id}/install")
def market_install(item_id: str, http_request: Request):
    from core.marketplace import MarketplaceError, install_item

    require_permission(http_request, Permission.MANAGE_RUNTIME)
    try:
        return install_item(item_id)
    except MarketplaceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/market/items/{item_id}/uninstall")
def market_uninstall(item_id: str, http_request: Request):
    from core.marketplace import MarketplaceError, uninstall_item

    require_permission(http_request, Permission.MANAGE_RUNTIME)
    try:
        return uninstall_item(item_id)
    except MarketplaceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/models")
def list_models(http_request: Request, provider: str = "", refresh: bool = False):
    """Available models for a configured provider."""
    require_permission(http_request, Permission.READ_STATE)
    _require_administrative_rate_limit(_models_limiter, http_request, "/models")
    agent = _require_agent(http_request)
    known_names = {provider_status["name"] for provider_status in agent.pool.status()}
    if not provider:
        raise HTTPException(status_code=400, detail="provider query parameter is required")
    if provider not in known_names:
        raise HTTPException(status_code=404, detail=f"Provider '{provider}' not found")
    try:
        return {"provider": provider, "models": agent.pool.list_models(provider, refresh=refresh)}
    except Exception:
        logger.exception("models fetch failed")
        raise HTTPException(status_code=500, detail="Failed to fetch models")


@app.get("/approvals")
def list_approvals(http_request: Request):
    """List pending high-impact actions for the authenticated client session."""
    require_permission(http_request, Permission.READ_STATE)
    return {"approvals": _require_agent(http_request).pending_approvals()}


@app.post("/approvals/{request_id}")
def decide_approval(
    request_id: str,
    decision: ApprovalDecisionRequest,
    http_request: Request,
):
    """Approve or reject one pending action and execute only after approval."""
    require_permission(http_request, Permission.APPROVE)
    agent = _require_turn_agent(http_request)
    try:
        approval = agent.decide_approval(request_id, decision.approve)
        if not decision.approve:
            return {"approval": approval, "executed": False}
        result = agent.execute_approved(request_id)
        return {
            "approval": {**approval, "status": "executed"},
            "executed": True,
            "result": {
                "success": result.success,
                "output": result.output,
                "error": result.error,
            },
        }
    except KeyError as exc:
        logger.warning("Approval request not found: %s", exc)
        raise HTTPException(status_code=404, detail="Approval request not found") from exc
    except ValueError as exc:
        logger.warning("Approval request cannot be completed: %s", exc)
        raise HTTPException(status_code=409, detail="Approval request cannot be completed") from exc
    finally:
        agent.release_turn()


@app.post("/runtime/reload")
def reload_runtime(http_request: Request):
    """Reload provider configuration and clear cached HTTP sessions."""
    require_permission(http_request, Permission.MANAGE_RUNTIME)
    _require_administrative_rate_limit(_reload_limiter, http_request, "/runtime/reload")
    cleared_sessions = runtime.session_count
    if not runtime.refresh():
        logger.error("Runtime reload failed: %s", runtime.error or "unknown error")
        raise HTTPException(status_code=503, detail="Runtime reload failed")
    return {
        "status": "ok",
        "agent_ready": runtime.is_ready,
        "sessions_cleared": cleared_sessions,
        "version": __version__,
    }


@app.post("/chat")
def chat(request: ChatRequest, http_request: Request):
    require_permission(http_request, Permission.CHAT)
    ip = _get_client_ip(http_request)
    if not _chat_limiter.is_allowed(ip):
        retry = _chat_limiter.get_retry_after(ip)
        logger.warning("Rate limit exceeded on /chat from %s", ip)
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded. Max 30 requests/minute.",
            headers={"Retry-After": str(int(retry) + 1)},
        )

    logger.info("Chat request from %s (stream=%s)", ip, request.stream)
    agent = _require_turn_agent(http_request)

    if request.stream:
        return StreamingResponse(
            _sse_generator(agent, request.message, release_turn=True,
                           provider=request.provider, model=request.model),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    try:
        tool_calls_log = []

        def record_tool_call(name, args, result):
            tool_calls_log.append({
                "tool": name,
                "args": args,
                "success": result.success,
                "output": result.output[:200],
            })

        response = agent.run(request.message, provider=request.provider, model=request.model,
                             tool_result_callback=record_tool_call)
    except ValueError as e:
        logger.warning("Chat validation error: %s", e)
        raise HTTPException(status_code=400, detail="Invalid chat request")
    except Exception as e:
        logger.error("Chat error: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")
    finally:
        agent.release_turn()

    return {
        "response": response,
        "tool_calls": tool_calls_log
    }


@app.post("/chat/stream")
def chat_stream(request: ChatRequest, http_request: Request):
    require_permission(http_request, Permission.CHAT)
    ip = _get_client_ip(http_request)
    if not _chat_limiter.is_allowed(ip):
        retry = _chat_limiter.get_retry_after(ip)
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded. Max 30 requests/minute.",
            headers={"Retry-After": str(int(retry) + 1)},
        )

    agent = _require_turn_agent(http_request)
    return StreamingResponse(
        _sse_generator(agent, request.message, release_turn=True,
                       provider=request.provider, model=request.model),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _sse_generator(agent, message: str, release_turn: bool = False,
                   provider: str | None = None, model: str | None = None):
    """Yield one terminal SSE event and optionally release the session turn."""
    terminal_emitted = False
    try:
        for event in agent.stream_run(message, provider=provider, model=model):
            if event.get("type") == "done":
                terminal_emitted = True
            yield f"data: {json.dumps(event)}\n\n"
    except RuntimeError as exc:
        logger.exception("SSE stream error")
        if not terminal_emitted:
            if "All providers failed" in str(exc):
                msg = ("All providers failed. Check API keys (hellochusquis config) "
                       "or start a local model (Ollama).")
            else:
                msg = "Stream failed. Check server logs."
            yield f'data: {json.dumps({"type": "error", "content": msg})}\n\n'
    except Exception:
        logger.exception("SSE stream error")
        if not terminal_emitted:
            yield f'data: {json.dumps({"type": "error", "content": "Stream failed. Check server logs."})}\n\n'
    finally:
        if release_turn:
            agent.release_turn()
    # Terminal marker lives outside finally: yielding there after a client
    # disconnect raises "generator ignored GeneratorExit".
    if not terminal_emitted:
        yield f'data: {json.dumps({"type": "done"})}\n\n'


@app.post("/feedback")
def feedback(request: FeedbackRequest, http_request: Request):
    require_permission(http_request, Permission.CHAT)
    ip = _get_client_ip(http_request)
    if not _feedback_limiter.is_allowed(ip):
        retry = _feedback_limiter.get_retry_after(ip)
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded. Max 10 feedback requests/minute.",
            headers={"Retry-After": str(int(retry) + 1)},
        )
    logger.info("Feedback received: type=%s from %s", request.type, ip)
    from core.learning import add_feedback
    add_feedback(request.type, request.context)
    return {"status": "ok", "message": "Feedback saved"}


@app.post("/clear")
def clear_history(http_request: Request):
    require_permission(http_request, Permission.CHAT)
    agent = _require_turn_agent(http_request)
    try:
        result = agent.clear_conversation()
        return {"status": "ok", "message": "History cleared", **result}
    finally:
        agent.release_turn()


@app.get("/history")
def get_history(http_request: Request):
    require_permission(http_request, Permission.READ_STATE)
    return {"messages": _require_agent(http_request).history.get()}


@app.get("/audit")
def get_audit_events(http_request: Request, limit: int = 100):
    """Return redacted approval events recorded for the requesting session."""
    require_permission(http_request, Permission.READ_STATE)
    return {"events": _require_agent(http_request).audit_events(limit=limit)}


@app.get("/users")
def list_users(http_request: Request):
    """List principals without exposing any secret material."""
    require_permission(http_request, Permission.MANAGE_USERS)
    return {"users": [principal.public_view() for principal in default_store().list_principals()]}


@app.post("/users")
def create_user(request: CreateUserRequest, http_request: Request):
    """Create a principal and return its token exactly once."""
    require_permission(http_request, Permission.MANAGE_USERS)
    _require_administrative_rate_limit(_users_limiter, http_request, "/users")
    try:
        principal, token = default_store().create(request.name, parse_role(request.role))
    except IdentityError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    logger.info("Created principal %s with role %s", principal.name, principal.role.value)
    return {"user": principal.public_view(), "token": token}


@app.delete("/users/{name}")
def revoke_user(name: str, http_request: Request):
    """Revoke a principal's token; existing sessions can no longer authenticate."""
    require_permission(http_request, Permission.MANAGE_USERS)
    try:
        principal = default_store().revoke(name)
    except IdentityError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    logger.info("Revoked principal %s", principal.name)
    return {"user": principal.public_view()}


def start(host: str = "127.0.0.1", port: int = 8080):
    """Start the API server without revealing authentication credentials."""
    logger.info("Starting authenticated HelloChusquis API on %s:%s", host, port)
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    start()
