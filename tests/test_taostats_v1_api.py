"""Taostats retired its old paths on Dec 1 2026 (HTTP 410). The module must use
the new /v1/... paths and read their fields, in rao or TAO."""
import bittensor_eco as be

DAY = 86_400


def fake_api(calls):
    hist = [{"timestamp": f"2026-12-{d:02d}T00:00:00Z", "staked_alpha": str(int((2_000_000 + d * 1_000) * 1e9))}
            for d in range(1, 30)]
    data = {
        be.P_STATS: {"data": {"issued": str(int(10_500_000 * 1e9)), "staked": str(int(7_000_000 * 1e9)),
                              "staked_alpha": str(int(2_029_000 * 1e9)), "staked_root": str(int(4_971_000 * 1e9)),
                              "free": str(int(3_500_000 * 1e9)), "timestamp": "2026-12-29T00:00:00Z"}},
        be.P_STATS_HIST: {"data": list(reversed(hist)), "pagination": {}},
        be.P_SUBNETS: {"data": [{"netuid": 0, "emission": "0"}, {"netuid": 64, "emission": "0.05"},
                                {"netuid": 8, "emission": "0.03"}]},
        be.P_NAMES: {"data": [{"netuid": 64, "subnet_name": "Chutes"}, {"netuid": 8, "subnet_name": "PTN"}]},
        be.P_POOLS: {"data": [{"netuid": 64, "price": "0.12", "market_cap": str(int(500_000 * 1e9)),
                               "tao_in_pool": str(int(90_000 * 1e9)), "symbol": "ש"},
                              {"netuid": 8, "price": "0.03", "market_cap": "200000", "tao_in_pool": "30000",
                               "symbol": "θ"}]},
        be.P_POOLS_AGG: {"data": [{"netuid": 64, "price_change_1_day": "2.5", "price_change_1_week": "-4.0",
                                   "tao_buy_volume_24_hr": "5000", "tao_sell_volume_24_hr": "3000",
                                   "tao_volume_24_hr": "8000"},
                                  {"netuid": 8, "price_change_1_day": "-1.0", "price_change_1_week": "3.0",
                                   "tao_buy_volume_24_hr": "1000", "tao_sell_volume_24_hr": "1500",
                                   "tao_volume_24_hr": "2500"}]},
    }

    def _get(path, params=None):
        calls.append(path)
        return data.get(path)
    return _get


def test_new_paths_and_fields(monkeypatch):
    calls = []
    monkeypatch.setattr(be, "_get", fake_api(calls))
    monkeypatch.setattr(be, "TAOSTATS_KEY", "tao-x:y")
    monkeypatch.setattr(be, "kv", None)
    be._cache.clear(); be._last_good.clear(); be._names_cache.clear()
    eco = be.get_tao_ecosystem()
    assert eco and eco["stats"]["supply_tao"] == 10_500_000 and eco["stats"]["staked_pct"] == 66.7
    assert eco["stats"]["alpha_share_pct"] == 29.0
    assert eco["flow"]["net_24h_tao"] == 1_000 and eco["flow"]["net_7d_tao"] == 7_000
    assert not any(c.startswith("/api/") for c in calls)            # nothing on the retired paths
    assert be.P_NAMES not in calls                      # never a 6th call in the same refresh
    calls.clear()
    be._cache.clear()                                   # the next refresh: names unknown, stats fresh
    eco2 = be.get_tao_ecosystem()
    assert be.P_NAMES in calls and be.P_STATS not in calls and be.P_STATS_HIST not in calls
    assert len(calls) <= 5
    by = {r["netuid"]: r for r in eco2["subnets"]["top"]}
    assert by[64]["name"] == "Chutes" and by[8]["name"] == "PTN"
    assert eco2["stats"]["supply_tao"] == 10_500_000    # reused from the last good read
    calls.clear()
    be._cache.clear()                                   # names known now: back to the normal 5
    be.get_tao_ecosystem()
    assert be.P_NAMES not in calls and be.P_STATS in calls


def test_tao_units():
    assert be._tao(2_500_000_000.0) == 2.5          # rao
    assert be._tao(30000.0) == 30000.0              # already TAO
    assert be._tao(None) is None
