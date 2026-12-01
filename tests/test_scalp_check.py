import scalp_check as sc


def test_analyse_tallies_blocking_steps():
    d = {"summary_14d": {"placed": 0, "filled": 0, "closed": 0, "pnl_usd": 0},
         "history": [], "open": {}, "max_open": 4,
         "runs": [{"at": "2026-12-01T13:15:00+00:00", "setups": ["SOL SHORT 104"],
                   "rejected": ["LEAN_FILTER: 1 skipped (premium SHORT, stable LONG)"],
                   "skipped": {"BTC": "HL price 2.3% off"}},
                  {"at": "2026-12-01T13:30:00+00:00", "setups": [], "rejected": ["OUTSIDE_SESSION"],
                   "reason": "AUTO_EXEC_OFF"}]}
    a = sc.analyse(d)
    assert a["runs"] == 2 and a["found"] == 1
    assert a["rejected"][0][1] == 1 and any("LEAN_FILTER" in k for k, _ in a["rejected"])
    assert a["hl_reason"] == [("AUTO_EXEC_OFF", 1)]
    text = sc.render_telegram(a)
    assert "1 setups found" in text and "BTC: HL price #% off" in text


def test_max_basis_testnet_3pct_mainnet_1pct(monkeypatch):
    import scalp_live as sl
    monkeypatch.delenv("SCALP_MAX_BASIS", raising=False)
    monkeypatch.setenv("HYPERLIQUID_ENV", "testnet")
    assert sl.max_basis() == 0.03
    monkeypatch.setenv("HYPERLIQUID_ENV", "mainnet")
    assert sl.max_basis() == 0.01
    monkeypatch.setenv("SCALP_MAX_BASIS", "0.02")
    assert sl.max_basis() == 0.02
    monkeypatch.setenv("HYPERLIQUID_ENV", "testnet")
    monkeypatch.delenv("SCALP_MAX_BASIS")
    table = {"BTC": {"sz_decimals": 5}}
    res = lambda s, t: s if s in t else None    # noqa: E731
    assert sl.untradeable("BTC", 100.0, table, {"BTC": "102"}, res) is None          # 2% off: ok on testnet
    assert "off" in sl.untradeable("BTC", 100.0, table, {"BTC": "104"}, res)         # 4%: still skipped
