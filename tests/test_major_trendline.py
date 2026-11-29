import patterns as pt


def bars(highs, lows=None):
    lows = lows or [h - 6 for h in highs]
    return [{"timestamp": i * 43_200_000, "open": h - 3, "high": h, "low": lo, "close": h - 3, "volume": 1}
            for i, (h, lo) in enumerate(zip(highs, lows))]


def tao_like():
    """A run-up to a top at bar 30, then a fall whose swing highs sit on one
    falling line (330 - 1.2/bar), one wick poking 3 above it, price still under."""
    h = [200 + 4 * i for i in range(31)]                      # up to the top: 320 at bar 30
    h[30] = 330.0
    for i in range(31, 200):
        line = 330 - 1.2 * (i - 30)
        h.append(line - 12 + (12 if i % 24 == 0 else 0) + (3 if i == 120 else 0))
    return bars(h)


def test_major_line_from_the_biggest_top_through_the_lower_highs():
    c = tao_like()
    ln = pt.detect_major_trendline(c)
    assert ln and ln["type"] == "resistance" and ln["scale"] == "major"
    assert ln["anchor"]["value"] == 330.0                     # the biggest swing high
    assert ln["touches"] >= 3                                 # it runs along the later highs
    assert ln["broken"] is None and ln["current_value"] > c[-1]["close"]


def test_a_close_through_the_line_between_its_anchors_disqualifies_it():
    c = tao_like()
    c[100]["close"] = 330 - 1.2 * 70 + 20                     # a CLOSE well above where the line would be
    ln = pt.detect_major_trendline(c)
    if ln:
        assert ln["point2"]["timestamp"] <= c[100]["timestamp"]   # only lines anchored before that close


def test_uptrend_mirrors_to_support_and_short_history_is_none():
    c = tao_like()
    flipped = [{**b, "high": 1000 - b["low"], "low": 1000 - b["high"], "open": 1000 - b["open"],
                "close": 1000 - b["close"]} for b in c]
    ln = pt.detect_major_trendline(flipped)
    assert ln and ln["type"] == "support"
    assert pt.detect_major_trendline(c[:10]) is None
