import oversized_check as oc


def test_section_lists_cut_trades_and_record_before_after():
    trades = [{"coin": "GRAM", "direction": "SHORT", "filled_ms": 1, "closed_ms": 1_797_638_400_000,
               "pnl_usd": 74.48, "r_mult": 6.53, "reduced_to_record": {"excess": 660, "outcome": "filled"}},
              {"coin": "SOL", "filled_ms": 1, "closed_ms": 2, "pnl_usd": -5.0, "r_mult": -0.5}]
    text = "\n".join(oc.section("testnet", trades))
    assert "testnet: 1 oversized trade(s) left out" in text and "GRAM SHORT · $+74.48 · 6.53R · cut 660" in text
    assert "before: 2 closed" in text and "after: 1 closed · win 0.0% · $-5.00 · avg -0.50R" in text
