"""OAuth device-flow login helpers for LLM providers (RFC 8628).

Tokens are stored by the caller in the provider config; this module only
acquires and refreshes them. Full token values are never printed.
"""
from __future__ import annotations

import time
import webbrowser
from typing import Callable, Optional

import httpx
from rich.console import Console

console = Console()
_console = console


class OAuthError(Exception):
    """User-facing OAuth failure; str(self) is safe to print."""


def print_user_code(user_code: str, verification_uri: str,
                    console: Optional[Console] = None) -> None:
    """Show the verification URI + user code. Never prints tokens."""
    out = console or _console
    out.print(f"\n[bold cyan]Open this URL in your browser:[/bold cyan] {verification_uri}")
    out.print(f"[bold]Enter code:[/bold] [bold yellow]{user_code}[/bold yellow]\n")


def device_flow(device_url: str, token_url: str, client_id: str, scope: str,
                open_browser: Callable[[str], None] = webbrowser.open,
                poll_interval: int = 5, timeout: float = 300.0,
                console_: Optional[Console] = None) -> dict:
    """Run an RFC 8628 device-code flow and return the token endpoint JSON.

    Raises OAuthError on timeout, denial, or expiry.
    """
    try:
        resp = httpx.post(device_url, data={"client_id": client_id, "scope": scope},
                          timeout=15)
        resp.raise_for_status()
        dev = resp.json()
    except (httpx.HTTPError, ValueError, KeyError) as e:
        raise OAuthError(f"Could not reach the login server: {e}") from e
    user_code = dev.get("user_code", "")
    verification_uri = dev.get("verification_uri", "")
    interval = int(dev.get("interval", poll_interval))
    expires_in = float(dev.get("expires_in", timeout))

    print_user_code(user_code, verification_uri, console_)
    open_browser(verification_uri)

    deadline = time.time() + min(expires_in, timeout)
    interval = max(interval, 1)
    while time.time() < deadline:
        # Never sleep past the deadline: the server's interval may be longer
        # than the remaining budget (poll_interval defaults to 5s).
        time.sleep(min(interval, max(0.0, deadline - time.time())))
        try:
            tok = httpx.post(token_url, data={
                "client_id": client_id,
                "device_code": dev["device_code"],
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            }, timeout=15)
            tok.raise_for_status()
            payload = tok.json()
        except httpx.HTTPError:
            # Read the error body: an explicit denial/expiry is not a
            # transient blip and must not be polled until the deadline.
            try:
                payload = tok.json()
            except Exception:
                payload = {}
            error = payload.get("error") if isinstance(payload, dict) else None
            if error == "access_denied":
                raise OAuthError("Authorization denied in the browser.")
            if error == "expired_token":
                raise OAuthError("Device code expired — try logging in again.")
            if error:
                raise OAuthError(f"OAuth error: {error}")
            # Transient server/network blip: keep polling until the deadline.
            continue
        except (ValueError, KeyError) as e:
            raise OAuthError(f"Lost connection to the login server: {e}") from e
        if "access_token" in payload:
            return payload
        error = payload.get("error")
        if error == "authorization_pending":
            continue
        if error == "slow_down":
            interval += 5
            continue
        if error == "expired_token":
            raise OAuthError("Device code expired — try logging in again.")
        if error == "access_denied":
            raise OAuthError("Authorization denied in the browser.")
        if error:
            raise OAuthError(f"OAuth error: {error}")
    raise OAuthError("Timed out waiting for authorization — try again.")


# ── Provider-specific flows ────────────────────────────────────────────────

COPILOT_BASE_URL = "https://api.githubcopilot.com"
COPILOT_MODELS = ["gpt-4o", "gpt-4o-mini", "claude-sonnet-4", "o3-mini"]
QWEN_FALLBACK_BASE_URL = "https://portal.qwen.ai/v1"
QWEN_MODELS = ["qwen3-coder-plus", "qwen3-coder-flash"]


def login_copilot(open_browser: Optional[Callable[[str], None]] = None) -> dict:
    """GitHub device flow → Copilot API token.

    Returns {access_token, refresh (long-lived GitHub token), expires_at,
    base_url, models}. The Copilot token itself expires ~30 min; the GitHub
    token is kept to re-exchange it (see refresh_oauth).
    """
    gh = device_flow(
        "https://github.com/login/device/code",
        "https://github.com/login/oauth/access_token",
        client_id="Iv1.b507a08c87ecfe98",
        scope="read:user",
        open_browser=open_browser or webbrowser.open,
    )
    try:
        resp = httpx.get(
            "https://api.github.com/copilot_internal/v2/token",
            headers={"Authorization": f"token {gh['access_token']}",
                     "User-Agent": "HelloChusquis"},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
    except (httpx.HTTPError, ValueError, KeyError) as e:
        raise OAuthError(f"Copilot token exchange failed: {e}") from e
    if not data.get("token"):
        raise OAuthError("Copilot token exchange failed — is Copilot enabled on this account?")
    return {
        "access_token": data["token"],
        "refresh": gh["access_token"],
        "expires_at": float(data.get("expires_at", time.time() + 1500)),
        "base_url": COPILOT_BASE_URL,
        "models": COPILOT_MODELS,
    }


def login_qwen(open_browser: Optional[Callable[[str], None]] = None) -> dict:
    """Qwen device flow → OpenAI-compatible portal token."""
    tok = device_flow(
        "https://chat.qwen.ai/api/v1/oauth2/device/code",
        "https://chat.qwen.ai/api/v1/oauth2/token",
        client_id="f0304373b74a44d2b584a3fb70ca9f56",
        scope="openid profile email model.completion",
        open_browser=open_browser or webbrowser.open,
    )
    resource = (tok.get("resource_url") or "").rstrip("/")
    return {
        "access_token": tok["access_token"],
        "refresh": tok.get("refresh_token", ""),
        "expires_at": time.time() + float(tok.get("expires_in", 3600)),
        "base_url": f"{resource}/v1" if resource else QWEN_FALLBACK_BASE_URL,
        "models": QWEN_MODELS,
    }


OAUTH_PROVIDERS = {
    "GitHub Copilot": {"oauth_provider": "copilot", "login": login_copilot},
    "Qwen": {"oauth_provider": "qwen", "login": login_qwen},
}


def refresh_oauth(entry: dict) -> dict:
    """Refresh an expired OAuth token using stored credentials.

    entry: provider config dict with an "oauth" key. Returns the same shape
    as the login flows: {access_token, refresh, expires_at}. Raises
    OAuthError telling the user to re-login when refresh fails.
    """
    meta = entry.get("oauth") or {}
    kind, secret = meta.get("provider"), meta.get("refresh")
    if not secret:
        raise OAuthError("No stored OAuth credentials — please re-login to this provider.")
    if kind == "copilot":
        try:
            resp = httpx.get(
                "https://api.github.com/copilot_internal/v2/token",
                headers={"Authorization": f"token {secret}",
                         "User-Agent": "HelloChusquis"},
                timeout=15,
            )
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError, KeyError) as e:
            raise OAuthError(f"Copilot token refresh failed: {e} — please re-login.") from e
        if not data.get("token"):
            raise OAuthError("Copilot token refresh failed — please re-login.")
        return {"access_token": data["token"], "refresh": secret,
                "expires_at": float(data.get("expires_at", time.time() + 1500))}
    if kind == "qwen":
        try:
            resp = httpx.post(
                "https://chat.qwen.ai/api/v1/oauth2/token",
                data={"grant_type": "refresh_token", "client_id": "f0304373b74a44d2b584a3fb70ca9f56",
                      "refresh_token": secret},
                timeout=15,
            )
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError, KeyError) as e:
            raise OAuthError(f"Qwen token refresh failed: {e} — please re-login.") from e
        if not data.get("access_token"):
            raise OAuthError("Qwen token refresh failed — please re-login.")
        return {"access_token": data["access_token"],
                "refresh": data.get("refresh_token", secret),
                "expires_at": time.time() + float(data.get("expires_in", 3600))}
    raise OAuthError(f"Unknown OAuth provider: {kind} — please re-login.")
