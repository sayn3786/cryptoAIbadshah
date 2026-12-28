import json
import sys
from pathlib import Path
import pytest
from test_scalp_ml_monitor import client, AUTH  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
import read_scalp_chop as reader

PATH = "/api/hl/scalp/chop-monitor"


def test_access_and_projection(client, monkeypatch):
    import kv
    import hl_account
    detail = dict(symbol="ETH", direction="SHORT", close_ms=1800000, threshold=105,
                  final=108, regime=dict(applied=False, chop=55), secret="private")
    run = dict(at="1970-01-01T00:31:00+00:00", setups=["ETH"], score_details=[detail], size=5)
    audit = dict(event="entry", coin="ETH", symbol="ETH", direction="SHORT",
                 signal_slot_ms=1800000, strength=108, size=1, fill_px=5)
    store = {"scalp:runs:production": [run], "scalp:audit:production": [audit]}
    monkeypatch.setattr(kv, "kv_enabled", lambda: True)
    monkeypatch.setattr(kv, "get_strict", lambda key: json.dumps(store[key]))
    assert client.get(PATH).status_code == 401
    assert client.post(PATH, headers=AUTH).status_code in (401, 405)
    result = client.get(PATH, headers=AUTH)
    assert result.status_code == 200 and "no-store" in result.headers["Cache-Control"]
    assert not any(k in result.text for k in ("size", "fill_px", "private"))
    assert result.json["runs"][0]["details"][0]["chop"] == 55
    store["scalp:runs:production"] = None
    assert client.get(PATH, headers=AUTH).status_code == 503
    monkeypatch.setattr(hl_account, "_env", lambda: "mainnet")
    assert client.get(PATH, headers=AUTH).status_code == 401


def test_repeated_runs_and_matched_exits():
    j = dict(last_run=reader.iso(0), runs=1, gaps=[], signals={})
    entry = dict(event="entry", coin="ETH", symbol="ETH", direction="SHORT", slot=1800000, score=106)
    detail = dict(entry, threshold=105, applied=False, chop=55)
    run = dict(at="1970-01-01T00:31:00+00:00", setups=2, details=[detail, dict(detail, symbol="SOL", chop=None)])
    data = dict(network="testnet", floor=105, margin=150, expiry_hours=8, applied=False,
                runs=[run], audit=[entry, dict(entry, event="exit", coin="SOL", net=5)])
    assert reader.merge(j, data, [])["closed"] == 0
    data["audit"].append(dict(entry, event="exit", net=-1))
    for _ in range(2):
        result = reader.merge(j, data, [])
        assert result["groups"]["atLeast55"]["net"] == -1
        assert result["groups"]["missing"]["entries"] == 0
        assert len(j["gaps"]) == 1 and j["runs"] == 2 and result["closed"] == 1
    data["applied"] = True
    assert reader.merge(j, data, [])["warnings"]
    data["runs"] = []
    with pytest.raises(ValueError):
        reader.merge(j, data, [])
