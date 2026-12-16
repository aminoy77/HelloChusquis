from __future__ import annotations

import json
import time
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit
from pathlib import Path
from typing import List, Optional, Dict, Any

import httpx
import yaml

from core import oauth as oauth_module
from core.oauth import OAuthError

from core.logger import get_logger

logger = get_logger("provider")


def _accepts_thinking_toggle(provider: "Provider") -> bool:
    """True for servers that tolerate ``chat_template_kwargs``.

    OpenAI and Groq reject unknown request arguments with a 400 (which would
    exhaust the provider after two short messages); NVIDIA NIM and vLLM
    accept the toggle, and local servers ignore unknown fields.
    """
    base = (provider.base_url or "").lower()
    return "nvidia" in base or "vllm" in base or is_local_base(base)


def is_local_base(url: str) -> bool:
    """True for loopback base URLs (local servers: no key, generous timeout).

    Single source of truth — provider timeouts, setup key prompts and the
    web server all share it. Covers IPv6 loopback, which substring checks
    missed (Ollama on [::1] was treated as remote).
    """
    base = (url or "").lower()
    return (
        "localhost" in base
        or "127.0.0.1" in base
        or "[::1]" in base
        or base.startswith("::1")
        or base.startswith("http://::1")
    )


def validate_provider_base_url(base_url: str) -> str:
    """Return a canonical provider endpoint or reject unsafe URL components."""
    if not isinstance(base_url, str):
        raise ValueError("Provider base URL must be a string")

    candidate = base_url.strip()
    try:
        parsed = urlsplit(candidate)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Provider base URL must have a valid host and port") from exc

    if parsed.scheme not in {"http", "https"}:
        raise ValueError("Provider base URL must use http or https scheme")
    if not parsed.hostname:
        raise ValueError("Provider base URL must have a valid host")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Provider base URL must not include credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("Provider base URL must not include query or fragment")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("Provider base URL must have a valid host and port")

    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))


def public_provider_base_url(base_url: str) -> str:
    """Return a redacted endpoint for status, including legacy configurations."""
    try:
        parsed = urlsplit(base_url)
        host = parsed.hostname
        port = parsed.port
    except (TypeError, ValueError):
        return "[invalid provider URL]"

    if parsed.scheme not in {"http", "https"} or not host:
        return "[invalid provider URL]"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port is not None else host
    return urlunsplit((parsed.scheme, netloc, parsed.path.rstrip("/"), "", ""))


@dataclass
class Provider:
    """Configuration and runtime state for a single LLM provider."""

    name: str
    base_url: str
    api_key: str
    model: str
    priority: int
    exhausted: bool = False
    exhausted_at: float = 0.0
    avg_response_time: float = 0.0
    total_calls: int = 0
    failed_calls: int = 0
    oauth: Optional[Dict[str, Any]] = None


class ProviderPool:
    """Manage a collection of :class:`Provider` instances.

    The pool loads providers from a YAML configuration file, selects an
    available provider for each request, and tracks simple performance
    metrics.
    """

    def __init__(
        self,
        config_path: str | Path = "config.yaml",
        config: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.providers: List[Provider] = []
        self.reset_after_seconds: float = 3600  # default 1 hour
        self.timeout: int = 15  # seconds
        self._models_cache: Dict[str, tuple] = {}  # name -> (fetched_at, models)
        if config is None:
            self._load(Path(config_path))
        else:
            self._load_config(config, source="provided configuration")

    # ---------------------------------------------------------------------
    # Configuration loading
    # ---------------------------------------------------------------------
    def _load(self, config_path: Path) -> None:
        """Load provider definitions from *config_path*.

        Configurations containing only local providers are valid: they have no
        API key by design, so the first existing file remains a candidate even
        when its valid-key count is zero.
        """
        from pathlib import Path as PathLib

        def load_config(path: Path) -> tuple[Optional[dict], int]:
            if not path.is_file():
                return None, 0
            with path.open() as f:
                loaded = yaml.safe_load(f) or {}
            providers_list = loaded.get("providers", [])
            if isinstance(providers_list, dict):
                providers_list = list(providers_list.values())
            valid_count = sum(
                1 for provider in providers_list if provider.get("api_key", "").strip()
            )
            return loaded, valid_count

        possible_paths = [
            config_path,
            PathLib.home() / "config.yaml",
            PathLib.home() / ".hellochusquis" / "config.yaml",
        ]
        # Explicit path wins when it exists: callers (and tests) passing a
        # file expect that file, not the home config with the most keys.
        # ponytail: explicit-path priority; fall back to best-count only
        # when the explicit path is missing (default "config.yaml" case).
        if config_path.is_file():
            with config_path.open() as f:
                explicit = yaml.safe_load(f) or {}
            self._load_config(explicit, source=str(config_path))
            return
        best_config: Optional[dict] = None
        best_valid_count = -1
        best_path: Optional[Path] = None

        for path in possible_paths:
            loaded, valid_count = load_config(path)
            if loaded is not None and valid_count > best_valid_count:
                best_config = loaded
                best_valid_count = valid_count
                best_path = path
                if valid_count >= 2:
                    break

        if best_config is None or best_path is None:
            raise FileNotFoundError(
                f"Configuration file not found. Searched: {[str(path) for path in possible_paths]}"
            )
        self._load_config(best_config, source=str(best_path))

    def _load_config(self, config: Dict[str, Any], source: str) -> None:
        """Populate the pool from an already loaded configuration mapping."""
        settings = config.get("settings", {})
        self.reset_after_seconds = settings.get("provider_reset_hours", 1) * 3600
        self.timeout = settings.get("timeout_seconds", 15)

        providers_cfg_raw = config.get("providers", [])
        providers_list = (
            list(providers_cfg_raw.values())
            if isinstance(providers_cfg_raw, dict)
            else providers_cfg_raw
        )
        for provider_config in sorted(providers_list, key=lambda item: item.get("priority", 0)):
            provider = Provider(
                name=provider_config["name"],
                base_url=validate_provider_base_url(provider_config["base_url"]),
                api_key=provider_config.get("api_key", ""),
                model=provider_config["model"],
                priority=provider_config.get("priority", 0),
                oauth=provider_config.get("oauth"),
            )
            self.providers.append(provider)
        logger.info("Loaded %d providers from %s", len(self.providers), source)

    # ---------------------------------------------------------------------
    # Provider state helpers
    # ---------------------------------------------------------------------
    def _reset_if_needed(self, provider: Provider) -> None:
        """Reset *provider* if its exhausted interval has passed."""
        if provider.exhausted:
            elapsed = time.time() - provider.exhausted_at
            if elapsed >= self.reset_after_seconds:
                provider.exhausted = False
                provider.exhausted_at = 0.0
                logger.debug("Provider %s reset after %s seconds", provider.name, elapsed)

    def _available(self, tools: Optional[List[dict]] = None) -> List[Provider]:
        """Return a list of providers that are not currently exhausted.

        If *tools* is supplied, providers that cannot handle tools (e.g., Groq)
        are filtered out.
        """
        for p in self.providers:
            self._reset_if_needed(p)
        available = [p for p in self.providers if not p.exhausted]

        if tools:
            # No fallback to tool-incompatible providers (e.g., Groq): if no
            # capable provider remains, the caller surfaces a clear error.
            return [p for p in available if "groq.com" not in p.base_url.lower()]
        return available

    # ---------------------------------------------------------------------
    # Public API
    # ---------------------------------------------------------------------
    def chat_with_retry(
        self,
        messages: List[dict],
        tools: Optional[List[dict]] = None,
        max_retries: int = 3,
        provider_name: Optional[str] = None,
        model: Optional[str] = None,
        disable_thinking: bool = False,
        deadline: Optional[float] = None,
    ) -> dict:
        """Attempt to chat, retrying up to *max_retries* times on failure.

        If *provider_name* is given, only that provider is tried. If *model*
        is given, it overrides the provider's configured model for this call.

        The method delegates to :meth:`chat` and catches :class:`RuntimeError`
        from failed providers.
        """
        last_error: Optional[Exception] = None
        for attempt in range(max_retries):
            if deadline is not None and time.monotonic() >= deadline:
                break
            attempt_timeout = None if deadline is None else max(0.1, deadline - time.monotonic())
            try:
                return self.chat(messages, tools, provider_name=provider_name, model=model,
                                 disable_thinking=disable_thinking, timeout=attempt_timeout)
            except RuntimeError as exc:
                last_error = exc
                if attempt < max_retries - 1:
                    logger.warning(
                        "Chat attempt %d failed (%s); retrying", attempt + 1, exc
                    )
                    time.sleep(2)
                continue
        raise RuntimeError(f"All providers failed. Last error: {last_error}")

    def chat_stream(self, messages: List[dict], tools: Optional[List[dict]] = None,
                    provider_name: Optional[str] = None, model: Optional[str] = None,
                    disable_thinking: bool = False):
        """Stream a chat completion as SSE events.

        Yields {"type": "reasoning"|"chunk", "content": str} deltas,
        {"type": "tool_calls", "tool_calls": [...]} when the model requests
        tools (stream ends there), or {"type": "error", "message": str}.
        Fails over to the next provider only before the first chunk.
        """
        available = self._available(None if provider_name else tools)
        if not available:
            if tools and any(not p.exhausted for p in self.providers):
                yield {"type": "error", "message": "No tool-capable provider available "
                        "(e.g., Groq). Configure a provider that supports tools."}
                return
            yield {"type": "error", "message": "All providers exhausted. Try again later."}
            return
        if provider_name:
            preferred = [p for p in available if p.name == provider_name]
            rest = [p for p in available if p.name != provider_name]
            available = preferred + rest

        for provider in available:
            use_model = model if (not provider_name or provider.name == provider_name) else None
            start = time.time()
            started = False
            gen = self._call_stream(provider, messages, tools, model=use_model,
                                    disable_thinking=disable_thinking)
            try:
                for event in gen:
                    started = True
                    yield event
                # Successful stream: record the call and clear failures, like chat().
                elapsed = time.time() - start
                provider.avg_response_time = (
                    (provider.avg_response_time * provider.total_calls + elapsed)
                    / (provider.total_calls + 1)
                )
                provider.total_calls += 1
                provider.failed_calls = 0
                return
            except Exception as e:
                if isinstance(e, OAuthError):
                    provider.failed_calls += 1
                    if provider.failed_calls >= 2:
                        provider.exhausted = True
                        provider.exhausted_at = time.time()
                    yield {"type": "error", "message": str(e)}
                    return
                if started:
                    yield {"type": "error", "message": f"{provider.name}: {e}"}
                    return
                if isinstance(e, httpx.HTTPStatusError):
                    # _handle_http_error owns the failed_calls count here too.
                    self._handle_http_error(provider, e)
                else:
                    provider.failed_calls += 1
                    if provider.failed_calls >= 2:
                        provider.exhausted = True
                        provider.exhausted_at = time.time()
                logger.debug("stream error on %s: %s", provider.name, e)
                continue
        yield {"type": "error", "message": "All providers failed."}

    def _call_stream(self, provider: Provider, messages: List[dict],
                     tools: Optional[List[dict]], model: Optional[str] = None,
                     disable_thinking: bool = False, timeout: Optional[float] = None):
        """Yield SSE deltas from *provider*; raises before first chunk on error."""
        payload: Dict[str, Any] = {
            "model": model or provider.model,
            "messages": messages,
            "stream": True,
        }
        if disable_thinking and _accepts_thinking_toggle(provider):
            # Nemotron-style hybrid reasoning models accept this toggle;
            # unknown keys are ignored by other OpenAI-compatible servers.
            payload["chat_template_kwargs"] = {"thinking": False}
        supports_tools = "groq.com" not in provider.base_url.lower()
        if tools and supports_tools:
            payload["tools"] = tools

        base = (provider.base_url or "").lower()
        is_local = is_local_base(base)
        httpx_timeout = httpx.Timeout(connect=5.0,
                                read=120.0 if is_local else float(timeout or self.timeout),
                                write=10.0, pool=5.0)
        tool_calls: Dict[int, dict] = {}
        with httpx.Client(timeout=httpx_timeout) as client:
            self._refresh_oauth_if_needed(provider)
            headers = {"Content-Type": "application/json"}
            if (provider.api_key or "").strip():
                headers["Authorization"] = f"Bearer {provider.api_key}"
            if "api.githubcopilot.com" in base:
                headers["Copilot-Integration-Id"] = "hellochusquis"
                headers["Editor-Version"] = "hellochusquis/1.0"
            # client.stream(): with plain client.post() httpx downloads the
            # whole body before iter_lines runs — no incremental deltas ever
            # reached the UI and every answer appeared at once.
            with client.stream(
                "POST",
                f"{provider.base_url}/chat/completions",
                headers=headers,
                json=payload,
            ) as response:
                response.raise_for_status()
                for line in response.iter_lines():
                    line = (line or "").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        continue
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                    if reasoning:
                        yield {"type": "reasoning", "content": reasoning}
                    if delta.get("content"):
                        yield {"type": "chunk", "content": delta["content"]}
                    for frag in delta.get("tool_calls") or []:
                        idx = frag.get("index", 0)
                        acc = tool_calls.setdefault(idx, {"id": "", "function": {"name": "", "arguments": ""}})
                        if frag.get("id"):
                            acc["id"] = frag["id"]
                        fn = frag.get("function") or {}
                        if fn.get("name"):
                            acc["function"]["name"] = fn["name"]
                        if fn.get("arguments"):
                            acc["function"]["arguments"] += fn["arguments"]
            if tool_calls:
                ordered = [tool_calls[i] for i in sorted(tool_calls)]
                yield {"type": "tool_calls", "tool_calls": ordered}

    def chat(self, messages: List[dict], tools: Optional[List[dict]] = None,
             provider_name: Optional[str] = None, model: Optional[str] = None,
             disable_thinking: bool = False, timeout: Optional[float] = None) -> dict:
        """Send *messages* to the first available provider and return the response.

        When *provider_name* is supplied the pool only considers that provider;
        if it is unavailable the request still falls back to other providers so
        the UI selection is a preference, not a hard lock.

        Raises
        ------
        RuntimeError
            If no providers are ready or all attempts error.
        """
        available = self._available(None if provider_name else tools)
        if not available:
            if tools and any(not p.exhausted for p in self.providers):
                raise RuntimeError("No tool-capable provider available "
                                   "(e.g., Groq). Configure a provider that supports tools.")
            raise RuntimeError("All providers exhausted. Try again later.")

        if provider_name:
            preferred = [p for p in available if p.name == provider_name]
            if preferred:
                # Preference, not a hard lock: try the selected provider
                # first, then fall back to the rest (matches docstring).
                rest = [p for p in available if p.name != provider_name]
                available = preferred + rest

        last_error: Optional[Exception] = None
        for provider in available:
            start = time.time()
            try:
                # The requested model belongs to the preferred provider; fallbacks
                # use their own configured model (a groq model name 404s on Ollama).
                use_model = model if (not provider_name or provider.name == provider_name) else None
                result = self._call(provider, messages, tools, model=use_model,
                                    disable_thinking=disable_thinking, timeout=timeout)
                # Update timing statistics
                elapsed = time.time() - start
                provider.avg_response_time = (
                    (provider.avg_response_time * provider.total_calls + elapsed)
                    / (provider.total_calls + 1)
                )
                provider.total_calls += 1
                provider.failed_calls = 0
                return result
            except httpx.HTTPStatusError as e:
                # _handle_http_error owns the failed_calls count for HTTP
                # statuses (5xx needs exactly one increment per failure).
                self._handle_http_error(provider, e)
                last_error = e
                continue
            except oauth_module.OAuthError as e:
                provider.failed_calls += 1
                last_error = e
                continue
            except (httpx.TimeoutException, httpx.ConnectError) as e:
                provider.failed_calls += 1
                logger.debug("%s error for provider %s: %s", e.__class__.__name__, provider.name, e)
                if provider.failed_calls >= 2:
                    # Repeatedly unreachable: skip until the reset window.
                    # A lone blip never exhausts because success resets the count.
                    provider.exhausted = True
                    provider.exhausted_at = time.time()
                last_error = e
                continue
        raise RuntimeError(f"All providers failed. Last error: {last_error}")

    # ---------------------------------------------------------------------
    # Helper methods for error handling and API calls
    # ---------------------------------------------------------------------
    def _handle_http_error(self, provider: Provider, error: httpx.HTTPStatusError) -> None:
        """Log and mark the provider based on HTTP status codes.

        The provider is marked *exhausted* for rate-limit, quota, or auth errors.
        Silently skips without showing errors to the user.
        """
        status = error.response.status_code
        try:
            error_msg = error.response.json().get("error", {}).get("message", "")
        except Exception:
            error_msg = ""

        if status in (429, 402, 403, 401, 404, 405):
            # Config/quota problems: this provider cannot serve the request
            # until something changes. Exhaust it (the reset window brings it
            # back) instead of paying the round-trip on every message.
            provider.exhausted = True
            provider.exhausted_at = time.time()
        elif status in (400,):
            # Bad request — provider is healthy, don't penalize
            pass
        else:
            # 5xx and unknown: likely transient. One blip never exhausts —
            # two in a row do (success resets the count), like ConnectError.
            provider.failed_calls += 1
            if provider.failed_calls >= 2:
                provider.exhausted = True
                provider.exhausted_at = time.time()

        logger.debug(
            "Provider %s HTTP error (status %s). Message: %s",
            provider.name,
            status,
            error_msg,
        )

    def _call(self,
        provider: Provider,
        messages: List[dict],
        tools: Optional[List[dict]],
        model: Optional[str] = None,
        disable_thinking: bool = False,
        timeout: Optional[float] = None,
    ) -> dict:
        """Perform the HTTP request against *provider*.

        Returns the JSON payload on success; raises for HTTP errors.
        """
        payload: Dict[str, Any] = {
            "model": model or provider.model,
            "messages": messages,
        }
        if disable_thinking and _accepts_thinking_toggle(provider):
            payload["chat_template_kwargs"] = {"thinking": False}
        supports_tools = "groq.com" not in provider.base_url.lower()
        if tools and supports_tools:
            payload["tools"] = tools

        # Split timeouts: blackhole connects fail in 5s instead of 15s.
        # ponytail: read/write unchanged; only the connect phase shortens.
        # Local servers are free and slow (small CPU models + big tool
        # schemas), so they get a generous read budget instead of failing.
        base = (provider.base_url or "").lower()
        is_local = is_local_base(base)
        httpx_timeout = httpx.Timeout(connect=5.0,
                            read=120.0 if is_local else float(timeout or self.timeout),
                            write=10.0, pool=5.0)
        with httpx.Client(timeout=httpx_timeout) as client:
            self._refresh_oauth_if_needed(provider)
            # Keyless local servers (Ollama, LM Studio, llama.cpp) need no
            # auth header at all; an empty "Bearer " value makes httpx fail.
            headers = {"Content-Type": "application/json"}
            if (provider.api_key or "").strip():
                headers["Authorization"] = f"Bearer {provider.api_key}"
            if "api.githubcopilot.com" in (provider.base_url or "").lower():
                headers["Copilot-Integration-Id"] = "hellochusquis"
                headers["Editor-Version"] = "hellochusquis/1.0"
            response = client.post(
                f"{provider.base_url}/chat/completions",
                headers=headers,
                json=payload,
            )
            response.raise_for_status()
            return response.json()

    def _probe(self, provider: Provider) -> bool:
        """Cheap live check of a provider's /models endpoint."""
        try:
            self._refresh_oauth_if_needed(provider)
            with httpx.Client(timeout=httpx.Timeout(connect=2.0, read=3.0)) as client:
                headers = {"Authorization": f"Bearer {provider.api_key}"} if provider.api_key else {}
                response = client.get(f"{provider.base_url.rstrip('/')}/models", headers=headers)
                return response.is_success
        except Exception:
            return False

    def status(self, live: bool = False) -> List[dict]:
        """Return a summary of each provider's current state.

        The dict contains the name, model, readiness, average latency (ms),
        total calls and failures. With ``live=True`` the endpoint is probed so
        an unreachable provider is reported as unavailable instead of ready.
        """
        summary: List[dict] = []
        for p in self.providers:
            self._reset_if_needed(p)
            state = "exhausted" if p.exhausted else (
                "degraded" if p.failed_calls else "ready"
            )
            if live and state == "ready" and not self._probe(p):
                state = "unavailable"
            summary.append(
                {
                    "name": p.name,
                    "model": p.model,
                    "base_url": public_provider_base_url(p.base_url),
                    "status": state,
                    "avg_ms": round(p.avg_response_time * 1000) if p.avg_response_time else 0,
                    "calls": p.total_calls,
                    "failures": p.failed_calls,
                }
            )
        return summary

    def list_models(self, name: str, refresh: bool = False) -> List[str]:
        """Return the models available for a provider, with a short TTL cache.

        Best-effort: if the provider's /models endpoint can't be reached the
        list falls back to the provider's configured model.
        """
        now = time.time()
        cached = self._models_cache.get(name)
        if not refresh and cached and (now - cached[0]) < 300:
            return cached[1]

        provider = next((p for p in self.providers if p.name == name), None)
        if provider is None:
            return []

        models: List[str] = []
        try:
            from core.setup import fetch_available_models
            models = fetch_available_models(provider.base_url, provider.api_key, provider_name=provider.name)
        except Exception:
            models = []

        if provider.model and provider.model not in models:
            models.insert(0, provider.model)

        self._models_cache[name] = (now, models)
        logger.info("Fetched %d models for %s", len(models), name)
        return models

    def update_api_key(self, name: str, api_key: str):
        """Update API key for a provider."""
        for p in self.providers:
            if p.name == name:
                p.api_key = api_key
                logger.info("Updated API key for %s", name)
                return True
        return False

    def _refresh_oauth_if_needed(self, provider: Provider) -> None:
        """Refresh an expired OAuth token in memory before a call.

        ponytail: refresh is in-memory only — config keeps the long-lived
        refresh credential, so a restart just refreshes again. Persisting
        rotated refresh tokens needs a save path provider.py doesn't have.
        """
        if not provider.oauth:
            return
        if time.time() < float(provider.oauth.get("expires_at", 0)) - 60:
            return
        try:
            from core.oauth import OAuthError, refresh_oauth

            fresh = refresh_oauth({"oauth": provider.oauth})
        except OAuthError as e:
            logger.warning("OAuth refresh failed for %s: %s", provider.name, e)
            raise
        except httpx.HTTPError as e:
            # Network failure during refresh must fail over like any other
            # provider error, not escape as a raw traceback.
            raise OAuthError(f"OAuth refresh network error: {e}") from e
        provider.api_key = fresh["access_token"]
        provider.oauth["expires_at"] = fresh["expires_at"]
        if fresh.get("refresh"):
            provider.oauth["refresh"] = fresh["refresh"]
        logger.info("Refreshed OAuth token for %s", provider.name)

    def update_base_url(self, name: str, base_url: str):
        """Update base URL for a provider."""
        for p in self.providers:
            if p.name == name:
                p.base_url = validate_provider_base_url(base_url)
                logger.info("Updated base URL for %s", name)
                return True
        return False

    def update_model(self, name: str, model: str):
        """Update model for a provider."""
        for p in self.providers:
            if p.name == name:
                p.model = model
                logger.info("Updated model for %s to %s", name, model)
                return True
        return False

    def add_provider(self, name: str, api_key: str, base_url: str, model: str, priority: int = 1):
        """Add a new provider."""
        provider = Provider(
            name=name,
            api_key=api_key,
            base_url=validate_provider_base_url(base_url),
            model=model,
            priority=priority,
        )
        self.providers.append(provider)
        logger.info("Added provider %s", name)
        return True

    def remove_provider(self, name: str):
        """Remove a provider."""
        original = len(self.providers)
        self.providers = [p for p in self.providers if p.name != name]
        if len(self.providers) < original:
            logger.info("Removed provider %s", name)
            return True
        return False
