"""Read-only configuration checks must not become a capture or credential path."""
import hashlib
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import scalp_observation_pilot as pilot

ADDRESS = "0x" + "A" * 40
DIGEST = hashlib.sha256(ADDRESS.lower().encode()).hexdigest()
PATH = "/api/hl/scalp/observation-preflight"


@pytest.fixture
def configured(monkeypatch):
    import deploy_context
    import hl_account
    import kv
    import db
    import requests
    monkeypatch.setattr(deploy_context, "environment", lambda: "production")
    monkeypatch.setattr(hl_account, "account_address", lambda: ADDRESS)
    monkeypatch.setattr(hl_account, "_env", lambda: "testnet")
    monkeypatch.setattr(hl_account, "scope_tag", lambda: "")
    forbidden = Mock(side_effect=AssertionError("preflight attempted I/O or key access"))
    monkeypatch.setattr(hl_account, "override_key", forbidden)
    monkeypatch.setattr(hl_account, "account_state", forbidden)
    monkeypatch.setattr(kv, "claim_durable", forbidden)
    monkeypatch.setattr(db, "get_engine", forbidden)
    monkeypatch.setattr(requests, "post", forbidden)
    monkeypatch.setenv("HYPERLIQUID_AGENT_KEY", "private-key-must-not-appear")
    return forbidden


@pytest.mark.parametrize("change", [None, "address", "mainnet", "preview", "1d_context", "missing"])
def test_account_preflight_scope_and_redaction(configured, monkeypatch, change):
    import deploy_context
    import hl_account
    if change == "address": monkeypatch.setattr(hl_account, "account_address", lambda: "0x" + "b" * 40)
    if change == "mainnet": monkeypatch.setattr(hl_account, "_env", lambda: "mainnet")
    if change == "preview": monkeypatch.setattr(deploy_context, "environment", lambda: "preview")
    if change == "1d_context": monkeypatch.setattr(hl_account, "scope_tag", lambda: ":1d-testnet")
    if change == "missing": monkeypatch.setattr(hl_account, "account_address", lambda: "")
    result = pilot.account_preflight(DIGEST)
    assert result["ok"] is (change is None)
    assert result["read_only"] is True and result["activates_collection"] is False
    assert ADDRESS not in str(result) and DIGEST not in str(result)
    assert "private-key-must-not-appear" not in str(result)
    configured.assert_not_called()


@pytest.mark.parametrize("value", [None, "", "a" * 63, "A" * 64, True, "0x" + "1" * 40])
def test_invalid_digest_is_rejected_before_configuration_read(monkeypatch, value):
    import hl_account
    read = Mock(side_effect=AssertionError("should not inspect configuration"))
    monkeypatch.setattr(hl_account, "account_address", read)
    with pytest.raises(ValueError, match="INVALID_ACCOUNT_HASH"):
        pilot.account_preflight(value)
    read.assert_not_called()


@pytest.fixture
def client(configured, monkeypatch):
    import app
    import auth
    monkeypatch.setenv("AUTH_REQUIRED", "0")
    monkeypatch.setenv("HL_ADMIN_TOKEN", "synthetic-admin-token")
    monkeypatch.delenv("CRON_SECRET", raising=False)
    monkeypatch.setattr(auth, "is_admin", lambda: False)
    return app.app.test_client()


def test_route_rejects_anonymous_and_wrong_token_before_preflight(client, monkeypatch):
    inspect = Mock(side_effect=AssertionError("unauthorized configuration read"))
    monkeypatch.setattr(pilot, "account_preflight", inspect)
    for headers in ({}, {"x-hl-token": "wrong"}):
        result = client.get(PATH, query_string={"account_hash": DIGEST}, headers=headers)
        assert result.status_code == 401
    inspect.assert_not_called()


def test_route_returns_uncached_configuration_result(client, configured):
    result = client.get(PATH, query_string={"account_hash": DIGEST},
                        headers={"x-hl-token": "synthetic-admin-token"})
    assert result.status_code == 200 and result.get_json()["ok"] is True
    assert result.headers["Cache-Control"] == "no-store"
    assert DIGEST not in result.get_data(as_text=True)
    configured.assert_not_called()


def test_route_invalid_hash_and_sanitized_failure(client, monkeypatch):
    result = client.get(PATH, headers={"x-hl-token": "synthetic-admin-token"})
    assert result.status_code == 400
    inspect = Mock(side_effect=RuntimeError("private provider detail"))
    monkeypatch.setattr(pilot, "account_preflight", inspect)
    result = client.get(PATH, query_string={"account_hash": DIGEST},
                        headers={"x-hl-token": "synthetic-admin-token"})
    assert result.status_code == 503
    assert result.get_json() == {"ok": False, "error_code": "PREFLIGHT_UNAVAILABLE"}
    assert result.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("role", [None, "user", "user_admin", "superadmin", "admin"])
def test_route_uses_existing_operator_session_policy(configured, monkeypatch, role):
    import app
    import auth
    monkeypatch.setenv("AUTH_REQUIRED", "1")
    monkeypatch.delenv("CRON_SECRET", raising=False)
    monkeypatch.delenv("HL_ADMIN_TOKEN", raising=False)
    monkeypatch.setattr(auth, "current_user", lambda: {"role": role} if role else None)
    result = app.app.test_client().get(PATH, query_string={"account_hash": DIGEST})
    if role in ("admin", "superadmin"):          # owner, Dec 5 2026: superadmin = admin + mainnet
        assert result.status_code == 200 and result.get_json()["ok"] is True
    else:
        assert result.status_code in (401, 403)
    configured.assert_not_called()


@pytest.mark.parametrize("mode", ["ok", "missing", "unexpected", "error"])
def test_storage_probe_is_direct_ping_only(monkeypatch, mode):
    import kv
    forbidden = Mock(side_effect=AssertionError("write or fallback attempted"))
    for name in ("claim_durable", "claim", "get_value", "set_value", "_file_claim", "_file_load"):
        monkeypatch.setattr(kv, name, forbidden)
    monkeypatch.setattr(kv, "kv_enabled", lambda: mode != "missing")
    command = Mock(return_value="PONG" if mode == "ok" else "unexpected private detail")
    if mode == "error": command.side_effect = RuntimeError("private redis credentials")
    monkeypatch.setattr(kv, "_kv_cmd", command)
    result = pilot.storage_preflight()
    assert result["ok"] is (mode == "ok")
    assert result["redis_ping_ok"] is (mode == "ok")
    assert result["read_only"] is True and result["activates_collection"] is False
    assert result["claim_write_permissions_verified"] is False
    assert "private" not in str(result)
    if mode == "missing": command.assert_not_called()
    else: command.assert_called_once_with("PING")
    forbidden.assert_not_called()


def test_storage_route_auth_status_and_redaction(client, monkeypatch):
    path = "/api/hl/scalp/observation-storage-preflight"
    probe = Mock(return_value={"ok": True, "read_only": True})
    monkeypatch.setattr(pilot, "storage_preflight", probe)
    assert client.get(path).status_code == 401
    probe.assert_not_called()
    headers = {"x-hl-token": "synthetic-admin-token"}
    result = client.get(path, headers=headers)
    assert result.status_code == 200
    assert result.headers["Cache-Control"] == "no-store"
    probe.return_value = {"ok": False, "error_code": "DURABLE_STORE_UNAVAILABLE"}
    assert client.get(path, headers=headers).status_code == 503
    probe.side_effect = RuntimeError("private redis credentials")
    result = client.get(path, headers=headers)
    assert result.status_code == 503
    assert "private" not in result.get_data(as_text=True)
    assert result.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("mode", ["ok", "missing", "create_failed", "no_expiry", "nx_failed", "transport"])
def test_claim_probe_uses_only_one_isolated_expiring_key(monkeypatch, mode):
    import kv
    monkeypatch.setattr(kv, "kv_enabled", lambda: mode != "missing")
    command = Mock(side_effect=(RuntimeError("private credentials") if mode == "transport"
        else ["NO" if mode == "create_failed" else "OK",
              -1 if mode == "no_expiry" else 59,
              "OK" if mode == "nx_failed" else None]))
    monkeypatch.setattr(kv, "_kv_cmd", command)
    fallback = Mock(side_effect=AssertionError("cohort claim/fallback attempted"))
    monkeypatch.setattr(kv, "claim_durable", fallback)
    monkeypatch.setattr(kv, "_file_claim", fallback)
    result = pilot.claim_permission_probe()
    assert result["ok"] is (mode == "ok")
    assert result["claim_write_permissions_verified"] is (mode == "ok")
    assert result["activates_collection"] is False
    assert "private" not in str(result)
    if mode == "missing": command.assert_not_called()
    else:
        key = command.call_args_list[0].args[1]
        assert key.startswith("scalp-readiness-probe:")
        assert not key.startswith("scalp-observation:")
        assert command.call_args_list[0].args == ("SET", key, "1", "NX", "EX", 60)
        assert len({call.args[1] for call in command.call_args_list}) == 1
        if mode == "ok":
            assert command.call_args_list[1].args == ("TTL", key)
            assert command.call_args_list[2].args == ("SET", key, "1", "NX", "EX", 60)
    fallback.assert_not_called()


def test_claim_probe_requires_admin_and_explicit_json(client, monkeypatch):
    path = "/api/hl/scalp/observation-claim-probe"
    probe = Mock(return_value={"ok":True,"activates_collection":False})
    monkeypatch.setattr(pilot,"claim_permission_probe",probe)
    assert client.post(path,json={"probe":"temporary-60s-key"}).status_code == 401
    headers = {"x-hl-token":"synthetic-admin-token"}
    for payload in (None, [], {}, {"probe":"wrong"}):
        assert client.post(path,json=payload,headers=headers).status_code == 400
    probe.assert_not_called()
    result = client.post(path,json={"probe":"temporary-60s-key"},headers=headers)
    assert result.status_code == 200
    assert result.headers["Cache-Control"] == "no-store"
    probe.assert_called_once_with()
    probe.side_effect = RuntimeError("private credentials")
    result = client.post(path,json={"probe":"temporary-60s-key"},headers=headers)
    assert result.status_code == 503 and "private" not in result.get_data(as_text=True)


def test_probe_operator_page_never_runs_probe_on_get(client, monkeypatch):
    probe = Mock(side_effect=AssertionError("GET must not write"))
    monkeypatch.setattr(pilot, "claim_permission_probe", probe)
    path = "/api/hl/scalp/observation-claim-probe"
    assert client.get(path).status_code == 401
    result = client.get(path,headers={"x-hl-token":"synthetic-admin-token"})
    assert result.status_code == 200
    assert result.headers["Cache-Control"] == "no-store"
    assert 'Run temporary permission check' in result.get_data(as_text=True)
    probe.assert_not_called()
