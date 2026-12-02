import profile_shape_test as ps

H = 3_600_000


def day(prices, vols):
    return [{"timestamp": i * H, "open": p, "high": p + 0.5, "low": p - 0.5, "close": p, "volume": v}
            for i, (p, v) in enumerate(zip(prices, vols))]


def test_p_and_b_shapes():
    up = [100 + i for i in range(12)] + [111.5] * 12          # rally, then most hours parked at the top
    assert ps.shape_of(day(up, [1] * 12 + [10] * 12))["shape"] == "P"
    down = [111 - i for i in range(12)] + [100.5] * 12
    assert ps.shape_of(day(down, [1] * 12 + [10] * 12))["shape"] == "b"


def test_d_in_the_middle():
    mid = [100, 106, 112, 106] * 6
    vols = [1, 10, 1, 10] * 6
    assert ps.shape_of(day(mid, vols))["shape"] == "D"


def test_half_rule_needs_n_z_and_to_beat_same_close():
    rows = [{"shape": "P", "day": d * 86_400_000, "close_pos": 0.9, 1: 0.5, 3: 1.0 + (d % 3) * 0.1} for d in range(40)]
    rows += [{"shape": "D", "day": d * 86_400_000, "close_pos": 0.9, 1: 0.0, 3: 0.2} for d in range(40)]
    h = ps.half(rows)
    assert h["P"]["passes"] and h["P"]["same_close"][3]["avg"] == 0.2
    assert not ps.half(rows[:20] + rows[40:])["P"]["passes"]


def test_render_empty():
    assert "no data" in ps.render_telegram({"halves": {}})
