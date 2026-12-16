"""Telegram offset must only advance after the update is handled + delivered.

Regression test for the message-loss bug: the offset used to be persisted
before handle_text/sendMessage, so a crash or failed send dropped the update.
"""

import pathlib

from core.telegram_bridge import TelegramBridge


def _bridge(tmp_path: pathlib.Path, updates, fail_send: bool = False):
    bridge = TelegramBridge.__new__(TelegramBridge)
    bridge.offset = 100
    bridge._offset_path = tmp_path / "telegram_offset"
    bridge._offset_path.write_text("100")
    bridge.poll_timeout = 1
    bridge.allow = {1}
    sent = []
    state = {"fail_send": fail_send}

    def _api(method, payload):
        if method == "getUpdates":
            return {"result": updates}
        if method == "sendMessage":
            if state["fail_send"]:
                raise RuntimeError("network down")
            sent.append(payload)
            return {"ok": True}
        raise AssertionError(method)

    bridge._api = _api
    bridge.handle_text = lambda chat_id, text: "reply"
    bridge._save_offset = lambda: bridge._offset_path.write_text(str(bridge.offset))
    return bridge, sent


def _update(update_id: int):
    return {"update_id": update_id, "message": {"text": "hi", "chat": {"id": 1}}}


def test_offset_advances_only_after_delivery(tmp_path):
    bridge, sent = _bridge(tmp_path, [_update(200)])
    bridge.run_once()
    assert bridge.offset == 201
    assert len(sent) == 1
    assert bridge._offset_path.read_text() == "201"


def test_send_failure_keeps_offset_for_retry(tmp_path):
    bridge, sent = _bridge(tmp_path, [_update(300)], fail_send=True)
    bridge.run_once()
    # Not delivered -> offset must stay so the update is redelivered.
    assert bridge.offset == 100
    assert sent == []
    assert bridge._offset_path.read_text() == "100"

    # Recover: the same update is processed and delivered next poll.
    bridge, sent = _bridge(tmp_path, [_update(300)], fail_send=False)
    bridge.offset = 100
    bridge.run_once()
    assert bridge.offset == 301
    assert len(sent) == 1