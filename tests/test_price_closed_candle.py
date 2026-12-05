import os

ROOT = os.path.join(os.path.dirname(__file__), "..", "dashboard")
JS = open(os.path.join(ROOT, "js", "dashboard.js")).read()
HTML = open(os.path.join(ROOT, "index.html")).read()


def test_price_card_shows_the_last_closed_candle():
    body = JS[JS.index("function renderPrice"):]
    body = body[:body.index("\nfunction ", 10)]
    for k in ("priceClosedHead", "pcO", "pcH", "pcL", "pcC", "signals use this closed candle"):
        assert k in body
    assert "timeZone: 'UTC'" in body
    for k in ('id="priceClosed"', 'id="pcO"', 'id="pcC"', 'id="priceLiveTag"'):
        assert k in HTML
