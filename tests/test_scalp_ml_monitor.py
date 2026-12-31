import hashlib
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
PATH = "/api/hl/scalp/ml-monitor"
TOKEN = "mlread_" + "1" * 64
AUTH = {"Authorization": "Bearer " + TOKEN}


@pytest.fixture
def client(monkeypatch):
    import app
    import auth
    import hl_account
    import kv
    monkeypatch.setenv("SCALP_ML_READ_SHA256", hashlib.sha256(TOKEN.encode()).hexdigest())
    monkeypatch.setenv("VERCEL_ENV", "production")
    monkeypatch.setattr(app, "_deploy_env", lambda: "production")
    monkeypatch.setattr(auth, "enforcement_enabled", lambda: True)
    monkeypatch.setattr(auth, "current_user", lambda: None)
    monkeypatch.setattr(hl_account, "_env", lambda: "testnet")
    monkeypatch.setattr(kv, "kv_enabled", lambda: True)
    return app.app.test_client()


def test_isolation(client, monkeypatch):
    import auth
    import hl_account
    for path in ("/api/hl/scalp", "/api/hl/scalp/rf-shadow", "/api/hl/scalp/paired-shadow",
                 "/api/hl/scalp/signal-shadow", "/api/hl/scalp/btc-fast-shadow"):
        assert client.get(path, headers=AUTH).status_code in (401, 403)
    assert client.post(PATH, headers=AUTH).status_code in (401, 405)
    for enabled in (True, False):
        monkeypatch.setattr(auth, "enforcement_enabled", lambda: enabled)
        for hdr in ({}, {"Authorization": "Bearer mlread_" + "2"*64}):
            assert client.get(PATH, headers=hdr).status_code == 401
    monkeypatch.setenv("VERCEL_ENV", "preview")
    assert client.get(PATH, headers=AUTH).status_code == 401
    monkeypatch.setenv("VERCEL_ENV", "production")
    monkeypatch.setattr(hl_account, "_env", lambda: "mainnet")
    assert client.get(PATH, headers=AUTH).status_code == 401
    monkeypatch.setattr(hl_account, "_env", lambda: "testnet")
    monkeypatch.delenv("SCALP_ML_READ_SHA256")
    assert client.get(PATH, headers=AUTH).status_code == 401


def test_snapshot(client, monkeypatch):
    import kv
    import json
    for module in ("scalp_btc_fast_shadow", "scalp_paired_shadow", "scalp_rf_shadow", "scalp_signal_shadow"):
        monkeypatch.setattr(module+".report", lambda env: {"status": "tracking"})
    row = dict(symbol="ETH", coin="ETH", direction="SHORT", event="entry",
               protection="STOP_CONFIRMED", signal_slot_ms=1, at_ms=2, size=10)
    monkeypatch.setattr(kv, "get_strict", lambda k: json.dumps(
        [row, dict(row, direction="LONG"), dict(row, protection=None), dict(row, event="exit")]))
    response = client.get(PATH, headers=AUTH)
    assert response.status_code == 200 and "no-store" in response.headers["Cache-Control"]
    result = response.get_json()
    assert result["btc_fast"] == result["paired"] == result["signal"] == result["rf"] == {"status": "tracking"}
    assert result["short_entries"] == [dict(symbol="ETH", coin="ETH", signal_slot_ms=1,
                                            at_ms=2, protection="STOP_CONFIRMED")]
    monkeypatch.setattr(kv, "get_strict", lambda k: "invalid")
    assert client.get(PATH, headers=AUTH).status_code == 503


def test_reader_reconciliation():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from read_scalp_ml import check
    from scalp_paired_shadow import predict
    from scalp_rf_v1 import FIELDS
    x = [106, 20, 5, 44.6, 24.8, 1.12, 1.92, 1, 2]
    key = dict(symbol="ETH", slot=1798102800000, placed=1798102890000)
    pair = dict(key, **predict(x))
    rf = dict(key, features=dict(zip(FIELDS, x)), probability=pair["v1"])
    report = dict(status="tracking", count=1, threshold=.4)
    data = dict(network="testnet", paired=dict(report, events=[pair], disagreements=0),
                rf=dict(report, events=[rf]), signal=dict(report, events=[key]),
                short_entries=[dict(coin="ETH", signal_slot_ms=key["slot"], at_ms=key["placed"])])
    result = check(data)["pairs"][0]
    assert result["audit"] and result["recomputed_match"]
    pair["two_stage"] = .7
    assert not check(data)["pairs"][0]["recomputed_match"]
    data["paired"].update(events=[], count=0)
    assert check(data)["unmatched_audit"] == [("ETH", key["slot"])]
    data["rf"]["events"].append(rf)
    with pytest.raises(ValueError):
        check(data)


def test_btc_unavailable_is_isolated(client, monkeypatch):
    import kv
    monkeypatch.setattr(kv, "get_strict", lambda k: "[]")
    for module in ("scalp_paired_shadow", "scalp_rf_shadow", "scalp_signal_shadow"):
        monkeypatch.setattr(module+".report", lambda env: {"status": "tracking"})

    def failed(env):
        raise TimeoutError("private detail")

    monkeypatch.setattr("scalp_btc_fast_shadow.report", failed)
    response = client.get(PATH, headers=AUTH)
    assert response.status_code == 200
    assert response.get_json()["btc_fast"] == {"status": "unavailable"}
    assert response.get_json()["paired"]["status"] == "tracking"


def test_btc_verify_and_detect_mismatch():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from read_scalp_ml import check_btc, BTC_START
    from scalp_rf_v1 import FIELDS
    import scalp_btc_fast_shadow as study

    x = [106, 20, 5, 44.6, 24.8, 1.12, 1.92, 1, 2]
    p = study.rf.probability(x)
    assert p > .4
    key = dict(symbol="ETH", slot=BTC_START, placed=BTC_START+90000)
    event = dict(key, probability=p, features=x, btc_closes=[100,99,98,97,98],
                 reversal=True, ml_skip=False, would_skip=True)
    entries = [dict(coin="ETH", signal_slot_ms=BTC_START, at_ms=key["placed"])]
    rf = dict(events=[dict(key, probability=p, features=dict(zip(FIELDS, x)))])
    assert check_btc(None, entries, rf)["status"] == "unavailable"
    empty = check_btc(study.summarize([], []), entries, rf)
    assert empty["count"] == 0 and len(empty["unmatched_audit"]) == 1
    report = study.summarize([event], [])
    checked = check_btc(report, entries, rf)
    assert not checked["unmatched_audit"]
    row, = checked["events"]
    assert row["audit"] and row["rf_match"] and row["recomputed_match"] and row["would_skip"]
    event["btc_closes"][-1] = 96
    assert not check_btc(report, entries, rf)["events"][0]["recomputed_match"]
    with pytest.raises(ValueError):
        check_btc(study.summarize([event, event], []), entries, rf)
    event["btc_closes"] = []
    with pytest.raises(ValueError):
        check_btc(report, entries, rf)
