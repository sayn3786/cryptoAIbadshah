import os

JS = open(os.path.join(os.path.dirname(__file__), "..", "dashboard", "js", "dashboard.js")).read()


def test_live_flag_chart_runs_to_today():
    body = JS[JS.index("function renderFlagCharts"):]
    body = body[:body.index("\nfunction ", 10)]
    assert "const liveFlag = f.status !== 'failed'" in body
    assert "const endT   = liveFlag ? lastRowT : tightEnd;" in body
    assert "FLAG_LIVE_MAX_BARS * interval" in body
    assert "const FLAG_LIVE_MAX_BARS = 30;" in JS
