"""Telegram bridge: talk to HelloChusquis from Telegram. Standard library only.

Security: the bot answers ONLY allowlisted chat IDs (fail-fast without them).
The token never leaves memory except inside HTTPS calls to api.telegram.org.
"""
from __future__ import annotations

import json
import os
import threading
import urllib.request
from pathlib import Path
from typing import Callable

from core.logger import get_logger

logger = get_logger("telegram")

MAX_TEXT = 4096  # Telegram sendMessage limit


class TelegramAPI:
    """Minimal Bot API client (getUpdates long-poll + sendMessage)."""

    def __init__(self, token: str, request_fn: Callable | None = None):
        self.token = token
        self._request_fn = request_fn

    def call(self, method: str, params: dict) -> dict:
        if self._request_fn is not None:
            return self._request_fn(method, params)
        data = json.dumps(params).encode("utf-8")
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{self.token}/{method}",
            data=data, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=70) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def get_updates(self, offset: int, timeout: int) -> list:
        payload = self.call("getUpdates", {"offset": offset, "timeout": timeout,
                                           "allowed_updates": ["message"]})
        if not payload.get("ok"):
            raise RuntimeError(f"getUpdates failed: {payload}")
        return payload.get("result", [])

    def send_message(self, chat_id: int, text: str) -> None:
        payload = self.call("sendMessage", {"chat_id": chat_id, "text": text})
        if not payload.get("ok"):
            raise RuntimeError(f"sendMessage failed: {payload}")


def split_message(text: str, limit: int = MAX_TEXT) -> list:
    """Split long texts on line boundaries (hard-cut oversized lines)."""
    if len(text) <= limit:
        return [text]
    parts, cur, cur_len = [], [], 0
    for line in text.splitlines(keepends=True):
        if len(line) > limit:
            if cur:
                parts.append("".join(cur))
                cur, cur_len = [], 0
            parts.extend(line[i:i + limit] for i in range(0, len(line), limit))
        elif cur_len + len(line) > limit:
            parts.append("".join(cur))
            cur, cur_len = [line], len(line)
        else:
            cur.append(line)
            cur_len += len(line)
    if cur:
        parts.append("".join(cur))
    return parts or [text]


class TelegramBridge:
    """Poll loop. `transport(method, params)` + `handle_text(chat_id, text) -> str` injected."""

    def __init__(self, transport: Callable, handle_text: Callable,
                 allow_chats, poll_timeout: int = 25, backoff_s: float = 5.0):
        self.transport = transport
        self.handle_text = handle_text
        self.allow = {int(c) for c in (allow_chats or [])}
        if not self.allow:
            # Audit #13: an empty allowlist silently drops every message —
            # fail fast instead of shipping a dead bot.
            raise ValueError("TelegramBridge: allow_chats is empty — no chat would ever be answered")
        self.poll_timeout = poll_timeout
        self.backoff_s = backoff_s
        # Audit #13: persist the offset — in-memory only meant every restart
        # re-processed (and re-answered) up to 24h of old updates.
        self._offset_path = Path.home() / ".hellochusquis" / "telegram_offset"
        self.offset = self._load_offset()

    def _api(self, method: str, params: dict) -> dict:
        fn = getattr(self.transport, "call", None)
        if callable(fn):
            return fn(method, params)
        return self.transport(method, params)

    def _load_offset(self) -> int:
        try:
            return int(self._offset_path.read_text().strip())
        except (OSError, ValueError):
            return 0

    def _save_offset(self) -> None:
        try:
            self._offset_path.parent.mkdir(parents=True, exist_ok=True)
            # Atomic: a crash mid-write must not truncate the offset back to 0
            # (that would replay up to 24h of updates).
            tmp = self._offset_path.with_suffix(".tmp")
            tmp.write_text(str(self.offset))
            os.replace(tmp, self._offset_path)
        except OSError:
            pass

    def run_once(self) -> None:
        updates = self._api("getUpdates", {"offset": self.offset,
                                           "timeout": self.poll_timeout,
                                           "allowed_updates": ["message"]})
        results = updates.get("result", []) if isinstance(updates, dict) else updates
        for update in results or []:
            try:
                update_id = int(update.get("update_id", -1))
            except (TypeError, ValueError):
                continue
            msg = update.get("message") or {}
            text = msg.get("text", "")
            chat_id = (msg.get("chat") or {}).get("id")
            if not isinstance(text, str) or not text.strip() or chat_id is None:
                # Nothing to process; safe to acknowledge.
                self.offset = max(self.offset, update_id + 1)
                self._save_offset()
                continue
            try:
                chat_id = int(chat_id)
            except (TypeError, ValueError):
                self.offset = max(self.offset, update_id + 1)
                self._save_offset()
                continue
            if chat_id not in self.allow:
                logger.warning("Ignoring Telegram message from unauthorized chat %s", chat_id)
                self.offset = max(self.offset, update_id + 1)
                self._save_offset()
                continue
            try:
                reply = self.handle_text(chat_id, text.strip()) or ""
            except Exception:
                logger.exception("Telegram handler failed for chat %s", chat_id)
                reply = "The request could not be completed. Check server logs."
            if not reply.strip():
                reply = "(empty response)"
            try:
                for chunk in split_message(reply):
                    self._api("sendMessage", {"chat_id": chat_id, "text": chunk})
            except Exception:
                # Do not advance: the update must be retried so it isn't lost.
                logger.exception(
                    "Telegram send failed for chat %s; keeping update %s for retry",
                    chat_id, update_id,
                )
                break
            # Advance only after the update was fully processed and delivered.
            self.offset = max(self.offset, update_id + 1)
            self._save_offset()

    def run_forever(self, stop: threading.Event | None = None) -> None:
        waiter = stop if stop is not None else threading.Event()
        while not waiter.is_set():
            try:
                self.run_once()
            except KeyboardInterrupt:
                raise
            except Exception:
                logger.exception("Telegram poll failed; retrying in %ss", self.backoff_s)
                waiter.wait(self.backoff_s)
