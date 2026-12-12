import os
import sys
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import tracker_be_audit as t                                          # noqa: E402

H = t.HOUR_MS


def _sig(closed_h, hit_h=10, status="SL_HIT"):
    return {"id": 1, "symbol": "LINKUSDT", "timeframe": "1D", "direction": "SHORT", "status": status,
            "entry_price": "7.568", "closed_at": closed_h * H,
            "targets": [{"target_number": 1, "target_price": "7.0859", "hit_at": hit_h * H},
                        {"target_number": 2, "target_price": "5.47", "hit_at": None}]}


def test_bug_close_is_a_stop_dated_before_the_target():
    info = t.bug_close(_sig(closed_h=2))
    assert info == {"last_hit": 10 * H, "hits": 1, "next_tp": 5.47, "next_n": 2}
    assert t.bug_close(_sig(closed_h=12)) is None                     # a real stop after TP1
    assert t.bug_close(_sig(closed_h=2, status="TP_HIT")) is None


def test_after_path():
    s = _sig(closed_h=2)
    info = t.bug_close(s)
    c = lambda k, h, l: {"t": k * H, "h": h, "l": l}                  # noqa: E731
    assert t.after(s, info, [c(11, 7.2, 7.0), c(12, 7.6, 7.1)], 0) == {"outcome": "back to entry", "at": 12 * H}
    assert t.after(s, info, [c(11, 7.2, 5.4)], 0)["outcome"] == "TP2 reached"
    assert t.after(s, info, [c(11, 7.2, 7.0)], 99)["outcome"].startswith("still running")
    assert t.after(s, info, [], 0) == {"outcome": "no candles"}
    text = t.render([{"symbol": "LINK", "tf": "1D", "direction": "SHORT", "id": "1", "hits": 1, "last_hit": 10 * H,
                      "closed": 2 * H, "next": {"outcome": "still running (neither yet)"}}], 5,
                    [{"coin": "LINK", "direction": "SHORT", "closed_ms": 20 * H, "pnl_usd": 1.65, "r_mult": 0.55}])
    assert "closed by the bug" in text and "LINK SHORT closed" in text and "$+1.65 (+0.55R)" in text

class _HTTPError(Exception):
    pass


class _Response:
    def __init__(self, body, status=200):
        self.body = body
        self.status = status

    def raise_for_status(self):
        if self.status >= 400:
            raise _HTTPError("not for logs")

    def json(self):
        return self.body


def _page(items, total=None, offset=0):
    total = len(items) if total is None else total
    return _Response({"items": items, "offset": offset, "limit": t.PAGE, "total": total,
                      "has_more": offset + len(items) < total})


def _book(trades=None):
    return _Response({"network": "mainnet", "trades": [] if trades is None else trades})


def _full_page():
    return [dict(_sig(closed_h=12), id=i+1) for i in range(t.PAGE)]


class TestAuditResponses(unittest.TestCase):
    def run_audit(self, replies, argv=(), candle=None):
        calls = []
        replies = iter(replies)

        def get(url, **kwargs):
            calls.append((url, kwargs.get("params")))
            return next(replies)

        def post(*args, **kwargs):
            self.assertIsNotNone(candle, "unexpected candle request")
            return candle

        def no_dispatch(*args, **kwargs):
            self.fail("an incomplete audit must not attempt a Telegram dispatch")

        modules = {
            "requests": SimpleNamespace(get=get, post=post, RequestException=_HTTPError),
            "entry_exit_compare": SimpleNamespace(split_message=no_dispatch),
            "weekly_report": SimpleNamespace(send_private=no_dispatch),
        }
        stdout, stderr = StringIO(), StringIO()
        with patch.dict(os.environ, {"APP_URL": "https://audit.invalid", "CRON_SECRET": "mock-only"}), \
                patch.dict(sys.modules, modules), redirect_stdout(stdout), redirect_stderr(stderr):
            code = t.main(list(argv))
        return code, stdout.getvalue(), stderr.getvalue(), calls

    def assert_incomplete(self, result, stage):
        code, stdout, stderr, calls = result
        self.assertEqual(code, 2)
        self.assertEqual(stdout, "")
        self.assertIn(f"Audit incomplete: {stage}", stderr)
        self.assertNotIn("not for logs", stderr)
        return calls

    def test_first_history_errors_do_not_report_zero(self):
        for bad in (
            _Response({"items": [], "offset": 0, "limit": t.PAGE, "total": 0, "has_more": False}, 503),
            _Response({"error": "not for logs"}),
            _Response({"items": "not a list"}),
            _Response({"items": [], "offset": 0, "limit": t.PAGE, "total": 1, "has_more": True}),
            _page([{"id": "1"}]),
        ):
            with self.subTest(body=bad.body, status=bad.status):
                calls = self.assert_incomplete(self.run_audit([bad], ["--telegram"]), "signal history")
                self.assertEqual(len(calls), 1)

    def test_later_history_errors_do_not_report_partial_counts(self):
        for bad in (
            _Response({"error": "not for logs"}, 500),
            _page([], total=t.PAGE+1, offset=t.PAGE),
            _page([_sig(closed_h=12)], total=t.PAGE+1, offset=t.PAGE),  # duplicate ID
        ):
            with self.subTest(body=bad.body, status=bad.status):
                replies = [_page(_full_page(), total=t.PAGE+1), bad]
                calls = self.assert_incomplete(self.run_audit(replies, ["--telegram"]), "signal history")
                self.assertEqual([params["offset"] for _, params in calls], [0, t.PAGE])

    def test_page_cap_is_incomplete_when_history_continues(self):
        result = self.run_audit([_page(_full_page(), total=t.PAGE+1)], ["--max-pages", "1", "--telegram"])
        calls = self.assert_incomplete(result, "signal history continues beyond --max-pages")
        self.assertEqual(len(calls), 1)

    def test_full_final_page_at_cap_can_be_complete(self):
        code, stdout, stderr, _ = self.run_audit([_page(_full_page()), _book()], ["--max-pages", "1"])
        self.assertEqual(code, 0, stderr)
        self.assertIn(f"signals scanned: {t.PAGE}", stdout)

    def test_book_errors_do_not_report_zero(self):
        for bad in (
            _Response({"error": "not for logs"}, 503),
            _Response({"network": "mainnet"}),
            _book([{}]),
            _Response({"network": "testnet", "trades": []}),
        ):
            with self.subTest(body=bad.body, status=bad.status):
                result = self.run_audit([_page([]), bad], ["--telegram"])
                self.assert_incomplete(result, "1D mainnet book")

    def test_verified_empty_sources_report_zero(self):
        code, stdout, stderr, _ = self.run_audit([_page([]), _book()])
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stderr, "")
        self.assertIn("signals scanned: 0", stdout)
        self.assertIn("latest 120 returned): 0", stdout)

    def test_candle_failure_is_not_presented_as_verified_empty(self):
        for candle, label in (
            (_Response({"error": "not for logs"}), "candles unavailable"),
            (_Response([], 503), "candles unavailable"),
            (_Response([{"t": "bad"}]), "candles unavailable"),
            (_Response([]), "no candles"),
        ):
            with self.subTest(body=candle.body, status=candle.status):
                code, stdout, stderr, _ = self.run_audit([_page([_sig(closed_h=2)]), _book()], candle=candle)
                self.assertEqual(code, 0, stderr)
                self.assertIn(f"next: {label}", stdout)

    def test_complete_second_page_can_report_a_linked_close(self):
        signal = dict(_sig(closed_h=2), id=t.PAGE+1)
        trade = {"signal_id": signal["id"], "coin": "LINK", "direction": "SHORT", "state": "closed",
                 "reason": "closed after published pick", "closed_ms": 20*H}
        replies = [_page(_full_page(), total=t.PAGE+1), _page([signal], total=t.PAGE+1, offset=t.PAGE),
                   _book([trade])]
        code, stdout, stderr, _ = self.run_audit(replies, candle=_Response([]))
        self.assertEqual(code, 0, stderr)
        self.assertIn(f"signals scanned: {t.PAGE+1}", stdout)
        self.assertIn("latest 120 returned): 1", stdout)
