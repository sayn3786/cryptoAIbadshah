import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import daily_publication_monitor as monitor
import kv
import publication_evidence as evidence
import telegram


@pytest.mark.parametrize("error,category", [
    (RuntimeError("DURABLE_CLAIM_UNAVAILABLE"), "unconfigured"),
    (requests.Timeout("secret"), "timeout"),
    (requests.ConnectionError("secret"), "connection"),
    (kv.KVError("HTTP 403 - secret"), "access_denied"),
    (kv.KVError("HTTP 429 - secret"), "rate_limited"),
    (kv.KVError("HTTP 500 - secret"), "provider_5xx"),
    (kv.KVError("KV error: max requests limit exceeded secret"), "quota"),
    (kv.KVError("HTTP 429 - monthly limit reached secret"), "quota"),
    (ValueError("secret"), "invalid_response"),
    (RuntimeError("secret"), "unknown"),
])
def test_claim_blocked(monkeypatch, caplog, error, category):
    monkeypatch.setattr(evidence, "enabled", lambda: True)
    monkeypatch.setattr(kv, "claim_durable", Mock(side_effect=error))
    for module, name in [(kv, "release"), (evidence, "begin"), (telegram.requests, "post")]:
        monkeypatch.setattr(module, name, Mock())
    assert not telegram._post_message("secret", "secret", "secret", signal_ids=["secret"])
    assert json.loads(caplog.records[-1].message) == {
        "event": "daily_publication", "outcome": "claim_blocked", "kv_category": category}
    assert "secret" not in caplog.text
    kv.release.assert_not_called()
    evidence.begin.assert_not_called()
    telegram.requests.post.assert_not_called()


def test_failed_logging_preserves_accepted_result(monkeypatch):
    monkeypatch.setattr(monitor.LOG, "log", Mock(side_effect=RuntimeError()))
    monkeypatch.setattr(evidence, "enabled", lambda: True)
    monkeypatch.setattr(kv, "claim_durable", Mock(return_value=True))
    monkeypatch.setattr(evidence, "begin", Mock(return_value="attempt"))
    monkeypatch.setattr(evidence, "finish", Mock(side_effect=RuntimeError()))
    response = Mock()
    response.json.return_value = {"ok": True, "result": {"message_id": 7}}
    monkeypatch.setattr(telegram.requests, "post", Mock(return_value=response))
    assert telegram._post_message("fake", "fake", "fake", signal_ids=["id"])
    assert telegram.requests.post.call_count == 1
    assert evidence.finish.call_count == 1


def test_calendar():
    now = datetime(2026, 12, 16, 0, 30, tzinfo=timezone.utc)
    session = Mock()
    session.execute.return_value.mappings.return_value = [
        dict(day=(now - timedelta(days=i)).date(), generated=8, accepted=a,
             no_attempt=n, unresolved=u, rejected=r)
        for i, (a, n, u, r) in enumerate([(0, 8, 0, 0), (8, 0, 0, 0), (3, 5, 0, 0),
                                          (0, 8, 0, 0), (0, 0, 8, 0), (0, 0, 0, 8)])]
    result = monitor.report(session, "preview", now)
    assert session.execute.call_args.args[1]["env"] == "preview"
    assert [r["status"] for r in result["days"]] == [
        "pending", "accepted", "partial", "no_attempt", "no_acceptance", "no_acceptance", "no_signals"]
    assert result["days"][3]["day"] == "2026-12-13"


def test_admin_and_unavailable(monkeypatch):
    import app
    import db
    session = Mock(side_effect=RuntimeError("secret"))
    monkeypatch.setattr(db, "session_scope", session)
    with app.app.test_request_context("/api/closes/publication-health"):
        monkeypatch.setattr(app, "_hl_admin_ok", lambda: False)
        assert app.api_close_publication_health()[1] == 401
        session.assert_not_called()
        monkeypatch.setattr(app, "_hl_admin_ok", lambda: True)
        body, code, headers = app.api_close_publication_health()
        assert code == 503 and body.get_json() == {"status": "unavailable"}
        assert headers["Cache-Control"] == "no-store"
