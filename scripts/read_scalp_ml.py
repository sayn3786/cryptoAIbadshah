"""Cookie-free reader. No arguments, no redirects and no trading endpoints."""
import json
import math
import re
import sys
from datetime import datetime, timedelta, timezone
from http.client import HTTPSConnection
from pathlib import Path

BACKEND = str(Path(__file__).resolve().parents[1]/"backend")
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

FILE = Path.home()/".config"/"cryptostars"/"scalp-ml-read"
HOST = "cryptomarket-sigma.vercel.app"


def read():
    if FILE.is_symlink() or FILE.stat().st_mode & 0o077:
        raise PermissionError("private credential required")
    token = FILE.read_text().strip()
    if not re.fullmatch("mlread_[a-f0-9]{64}", token):
        raise ValueError("invalid credential")
    con = HTTPSConnection(HOST, timeout=30)
    try:
        con.request("GET", "/api/hl/scalp/ml-monitor", headers={"Authorization": "Bearer " + token})
        response = con.getresponse()
        if response.status != 200:
            raise SystemExit(f"Monitor HTTP {response.status}")
        return json.loads(response.read(4_000_000))
    finally:
        con.close()


def check(data):
    if data["network"] != "testnet":
        raise ValueError("network")
    p, r, s = [data[k] for k in ("paired", "rf", "signal")]
    out = {}
    for name, report in zip(("paired", "rf", "signal"), (p, r, s)):
        if report["status"] not in ("tracking", "complete", "awaiting_scan", "awaiting_outcomes"):
            raise ValueError(name + " unavailable")
        ids = {(e["symbol"], e["slot"]) for e in report["events"]}
        if len(ids) != len(report["events"]) or len(ids) != report["count"] or report["threshold"] != .4:
            raise ValueError(name + " count, threshold or duplicates")
        out[name] = {k: report[k] for k in ("status", "count", "resolved", "reasons") if k in report}
    audit = {(e["coin"], e["signal_slot_ms"]): e for e in data["short_entries"]}
    seen = set()
    pairs = []
    for e in sorted(p["events"], key=lambda row: row["placed"]):
        if not all(type(e[k]) in (int, float) and 0 <= e[k] <= 1 for k in ("v1", "setup", "two_stage")):
            raise ValueError("invalid probability")
        key = (e["symbol"], e["slot"])
        seen.add(key)
        row = audit.get(key)
        rf = next((v for v in r["events"] if (v["symbol"], v["slot"]) == key
                   and v["placed"] == e["placed"]), None)
        match = None
        if rf:
            from scalp_rf_v1 import FIELDS
            from scalp_paired_shadow import predict
            scores = predict([rf["features"][k] for k in FIELDS])
            match = all(math.isclose(v, e[k], abs_tol=1e-12, rel_tol=0) for k,v in scores.items())
            match = match and rf["probability"] == e["v1"]
        pairs.append(dict(e, audit=bool(row and row["at_ms"] == e["placed"]),
                          rf_present=bool(rf), recomputed_match=match,
                          sgt=datetime.fromtimestamp(e["placed"]/1000, timezone(timedelta(hours=8))).isoformat(),
                          v1_keep=e["v1"] >= .4, two_stage_keep=e["two_stage"] >= .4))
    out["pairs"] = pairs
    out["disagreements"] = sum(e["v1_keep"] != e["two_stage_keep"] for e in pairs)
    if out["disagreements"] != p["disagreements"]:
        raise ValueError("disagreement count")
    # First possible 15m scan after PR 632 went live, 2026-12-24 09:00 UTC.
    out["unmatched_audit"] = [k for k in audit if type(k[1]) is int and k[1] >= 1798102800000 and k not in seen]
    try:
        out["btc_fast"] = check_btc(data.get("btc_fast"), data["short_entries"], r)
    except (KeyError, TypeError, ValueError, OverflowError, AttributeError):
        out["btc_fast"] = {"status": "invalid"}
    return out


# First complete 15m slot after the PR 643 production rollout.
BTC_START = 1798642800000


def check_btc(report, entries, rf):
    if report is None:
        return {"status": "unavailable"}
    state = report["status"]
    if state in ("inactive", "unavailable"):
        return {"status": state}
    events = report["events"]
    count = len(events)
    resolved = report["resolved"]
    expected = "complete" if resolved == 50 else "awaiting_outcomes" if count == 50 else "tracking"
    if (state != expected or report["goal"] != 50 or report["threshold"] != .4
            or count != report["count"] or not 0 <= resolved <= count <= 50):
        raise ValueError("invalid study state")

    def key(e):
        return e["symbol"], e["slot"], e["placed"]

    audit = {(a.get("coin") or a["symbol"], a["signal_slot_ms"], a["at_ms"]) for a in entries
             if type(a.get("signal_slot_ms")) is int and a["signal_slot_ms"] >= BTC_START}
    baseline = {key(e): e for e in rf["events"]}
    seen = set()
    checks = []
    from scalp_rf_shadow import probability
    from scalp_rf_v1 import FIELDS
    for e in events:
        k = key(e)
        closes, x = e["btc_closes"], e["features"]
        if (k[1] < BTC_START or k[1] != k[2] // 900000 * 900000 or k[:2] in seen
                or len(closes) != 5 or len(x) != len(FIELDS)
                or not all(type(v) in (float, int) and math.isfinite(v) for v in closes + x)
                or min(closes) <= 0):
            raise ValueError("invalid BTC evidence")
        seen.add(k[:2])
        score = probability(x)
        turn = closes[3] < closes[0] and closes[4] > closes[3]
        skip = score < .4 or turn
        other = baseline.get(k)
        checks.append(dict(symbol=k[0], slot=k[1], audit=k in audit, probability=score,
                           reversal=turn, would_skip=skip,
                           rf_match=(other["probability"] == score and
                                     x == [other["features"][f] for f in FIELDS]) if other else None,
                           recomputed_match=(score == e["probability"] and e["reversal"] is turn
                                             and e["ml_skip"] is (score < .4)
                                             and e["would_skip"] is skip)))
    closed = {key(o) for o in report["outcomes"]}
    if (len(closed) != resolved or len(report["outcomes"]) != resolved
            or not closed.issubset(map(key, events))
            or report["would_skip"] != sum(e["would_skip"] for e in events)):
        raise ValueError("invalid BTC totals")
    # Missing bars can legitimately exclude an entry. Do not call it a lost trade.
    unmatched = sorted(audit - set(map(key, events))) if count < 50 else []
    return dict(status=state, count=count, resolved=resolved, goal=50, threshold=.4,
                events=checks, unmatched_audit=unmatched,
                **{k: report[k] for k in ("actual", "retained_only", "net_change", "would_skip",
                                          "missed_winners", "avoided_losses", "btc_only_skips")})


if __name__ == "__main__":
    try:
        print(json.dumps(check(read()), allow_nan=False))
    except Exception as exc:
        raise SystemExit("Monitor unavailable: " + type(exc).__name__) from None
