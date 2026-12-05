import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import create_manager as cm  # noqa: E402


class R:
    def __init__(self, code, j):
        self.status_code, self._j = code, j

    def json(self):
        return self._j


def test_takes_the_first_free_name_with_a_strong_password():
    calls = []

    def post(url, **kw):
        calls.append(kw["json"])
        if kw["json"]["username"] == "manager2":
            return R(400, {"ok": False, "error": "username already exists"})
        return R(200, {"ok": True})
    user, pw = cm.create("https://x", "s", post=post)
    assert user == "manager3" and len(pw) >= 16
    assert all(c["role"] == "user_admin" for c in calls) and calls[0]["password"] != calls[1]["password"]


def test_other_errors_stop_and_never_carry_the_password():
    user, why = cm.create("https://x", "s", post=lambda url, **kw: R(403, {"error_code": "FORBIDDEN"}))
    assert user is None and why == "HTTP 403 FORBIDDEN"


def test_sends_to_the_owner_chat_only(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_REPORT_CHAT_ID", "111")
    monkeypatch.setenv("TELEGRAM_EXTRA_CHAT_IDS", "222,333")
    sent = []
    assert cm.send_owner_only("hi", post=lambda url, json, timeout: sent.append(json) or R(200, {}))
    assert [s["chat_id"] for s in sent] == ["111"]
