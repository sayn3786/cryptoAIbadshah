"""
Auto-tuning of the 1D bot's EXISTING settings (owner, Dec 16 2026): testnet
first, mainnet only later and only when allowed.

Menu, fixed now; nothing outside it can ever be changed, and no code changes:
  reentry_gap_h   24 / 48 (live) / 72     the same-coin re-entry skip
  hold_days       5 / 7 (live) / 10       max hold before the market close
  shock           off / half15 (live)     the fast-drop exit before TP1

Weekly (GitHub Actions, auto-tune.yml): every value is replayed on 15m candles
with the live rules (1D 62+ engine signals on every close, one trade per coin,
engine levels, thirds, stop to entry after TP1, 8H exit, costs), the other two
settings at their live values. A value REPLACES the active one only if, in BOTH
halves (split at the median signal day):
  * avg R per trade >= the active value's + 0.03, AND total R not lower, AND
  * the per-DAY R difference (same days) has paired t >= 3 (stricter than the
    usual 2: several values are tested every week, so some look good by luck).
A random-walk dry run (`--dry-run`) checks how often that passes by chance.

Then (app, hl_reconcile-style pure state machine `on_verdict` / `tick`):
  * TESTNET applies a passing value at once - at most one change per 30 days.
  * After >= 14 days on testnet, if testnet's live trades since the change
    average no worse than its 30 trades before (-0.05R slack) and the latest
    replay still passes, MAINNET is scheduled for the next weekly close (Monday
    00:00 UTC = 8 AM SGT), or the monthly close when it is within 3 days. It
    is applied then only if HL_AUTO_TUNE_MAINNET=1 (otherwise announced only)
    and mainnet had no change in the last 30 days. Fresh replay and testnet
    evidence are checked again immediately before applying the change.
  * Any change is REVERTED if that book's drift alarm trips, or after >= 10
    live trades its average is more than 0.2R below the 30 trades before it.
Nothing is applied at all unless HL_AUTO_TUNE=1. Every step is announced on
the owner's private Telegram by the app.

    python -m auto_tune --days 900 --post        (Actions: replay + send the verdict)
    python -m auto_tune --dry-run 10
"""
from __future__ import annotations

import bisect
import json
import math
import os
import sys
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

DAY_MS, HOUR_MS = 86_400_000, 3_600_000
M15 = 15 * 60_000
MENU: Dict[str, Dict[str, Any]] = {
    "reentry_gap_h": {"values": [24, 48, 72], "live": 48, "name": "re-entry skip (hours)"},
    "hold_days": {"values": [5, 7, 10], "live": 7, "name": "max hold (days)"},
    "shock": {"values": ["off", "half15"], "live": "half15", "name": "fast-drop exit"},
}
GAP_R, MIN_T = 0.03, 3.0
TESTNET_WAIT_D, COOLDOWN_D, PROMOTE_SLACK_R, REVERT_R = 14, 30, 0.05, 0.20
MIN_LIVE_PROMOTE, MIN_LIVE_REVERT, BEFORE_N = 5, 10, 30
PROMOTE_VERDICT_MAX_AGE_D = 8  # weekly replay plus one day of scheduling slack


# ── the replay ───────────────────────────────────────────────────────────────
# walk variant -> (hold days, fast-drop exit on)
WALKS = {"base": (7, True), "hold5": (5, True), "hold10": (10, True), "noshock": (7, False)}


def scan(m15: Sequence[Dict], sym: str, fg: Dict[int, int], *, signal_fn: Optional[Callable] = None,
         h8_fn: Optional[Callable] = None) -> List[Dict]:
    """Every daily close with a 62+ signal (live has no cooldown), each walked
    once per variant in WALKS. `end` per variant = when the coin is free again."""
    import exit8h_recheck_test as er
    import reversal_1d_test as rv
    import shock_15m_test as s15
    import tao_case_1d_test as tc
    signal_fn = signal_fn or tc.signal_at
    h8_fn = h8_fn or er.signal_8h
    daily = s15.daily_from_15m(m15)
    h8 = er.h8_bars(m15)
    h8_end = {int(b["timestamp"]) + er.H8: i for i, b in enumerate(h8)}
    cache: Dict = {}
    starts = [int(b["timestamp"]) for b in m15]
    longest = max(d for d, _ in WALKS.values()) * 96
    out = []
    for i in range(rv.LOOKBACK - 1, len(daily)):
        window = list(daily[i - rv.LOOKBACK + 1:i + 1])
        ts = int(window[-1]["timestamp"])
        sig = signal_fn(window, sym, fg.get(ts // DAY_MS * DAY_MS)) or {}
        d, s = sig.get("direction"), float(sig.get("strength") or 0)
        if d not in ("LONG", "SHORT") or s < er.FLOOR:
            continue
        try:
            entry, stop = float(sig["entry"]), float(sig["sl"])
            tps = [float(x) for x in sig.get("tp_targets") or [] if x is not None]
        except (KeyError, TypeError, ValueError):
            continue
        if not tps:
            continue

        def flip(close_ms, _d=d):
            j = h8_end.get(close_ms)
            if j is None or j < er.H8_LOOKBACK - 1:
                return False
            key = (j, _d)
            if key not in cache:
                w = list(h8[j - er.H8_LOOKBACK + 1:j + 1])
                hs = h8_fn(w, sym, fg.get((close_ms - er.H8) // DAY_MS * DAY_MS)) or {}
                cache[key] = (hs.get("direction") in ("LONG", "SHORT") and hs["direction"] != _d
                              and float(hs.get("strength") or 0) >= er.FLOOR)
            return cache[key]
        j0 = bisect.bisect_left(starts, ts + DAY_MS)
        bars = m15[j0:j0 + er.FILL_B + longest]
        walks, ends = {}, {}
        for k, (days, shock) in WALKS.items():
            w = er.walk(d, entry, stop, tps, bars, "FULL", flip, hold_b=days * 96, shock=shock)
            if w["result"] in ("skip", "pending"):
                walks = None
                break
            walks[k] = w
            ends[k] = ts + DAY_MS + (w["bars"] if "r" in w else er.FILL_B) * M15
        if walks:
            out.append({"symbol": sym, "ts": ts, "direction": d, "strength": s, "walks": walks, "end": ends})
    return out


def book(evs: Sequence[Dict], walk: str, gap_h: float) -> List[Tuple[int, float]]:
    """(order day ts, R) of every FILLED trade the live book takes with this walk
    variant and re-entry gap: one trade per coin at a time; the gap judged at the
    pick's daily close against the coin's last filled same-way trade."""
    by: Dict[str, List[Dict]] = {}
    for e in evs:
        by.setdefault(e["symbol"], []).append(e)
    out = []
    for lst in by.values():
        free, prev = -1, None
        for e in sorted(lst, key=lambda x: x["ts"]):
            T = e["ts"] + DAY_MS
            if T < free:
                continue
            if prev and prev["direction"] == e["direction"] and T - prev["end"] < gap_h * HOUR_MS:
                continue
            w = e["walks"][walk]
            free = e["end"][walk]
            if "r" in w:
                out.append((e["ts"], w["r"]))
                prev = {"direction": e["direction"], "end": e["end"][walk]}
    return out


def config_trades(evs: Sequence[Dict], param: str, value: Any) -> List[Tuple[int, float]]:
    cfg = {k: m["live"] for k, m in MENU.items()}
    cfg[param] = value
    walk = ("noshock" if cfg["shock"] == "off" else
            {5: "hold5", 7: "base", 10: "hold10"}[int(cfg["hold_days"])])
    return book(evs, walk, float(cfg["reentry_gap_h"]))


def _stats(tr: Sequence[Tuple[int, float]]) -> Dict[str, Any]:
    rs = [r for _, r in tr]
    return {"n": len(rs), "avg_r": round(sum(rs) / len(rs), 4) if rs else None, "total_r": round(sum(rs), 2)}


def _paired_t(a: Sequence[Tuple[int, float]], b: Sequence[Tuple[int, float]], days: Sequence[int]) -> Optional[float]:
    da: Dict[int, float] = {}
    db: Dict[int, float] = {}
    for t, r in a:
        da[t] = da.get(t, 0.0) + r
    for t, r in b:
        db[t] = db.get(t, 0.0) + r
    diff = [da.get(d, 0.0) - db.get(d, 0.0) for d in days]
    n = len(diff)
    if n < 3:
        return None
    m = sum(diff) / n
    v = sum((x - m) ** 2 for x in diff) / (n - 1)
    return round(m / math.sqrt(v / n), 2) if v > 0 else None


def judge(evs: Sequence[Dict]) -> Dict[str, Any]:
    """Every ordered pair (candidate, current) inside each menu item, per half."""
    if not evs:
        return {"pairs": [], "n_signals": 0}
    ts = sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    days = sorted({e["ts"] for e in evs})
    halves = {"older": [d for d in days if d < split], "recent": [d for d in days if d >= split]}
    pairs = []
    for param, m in MENU.items():
        trades = {v: config_trades(evs, param, v) for v in m["values"]}
        for cand in m["values"]:
            for cur in m["values"]:
                if cand == cur:
                    continue
                row: Dict[str, Any] = {"param": param, "candidate": cand, "current": cur, "halves": {}}
                ok = True
                for h, hd in halves.items():
                    hs = set(hd)
                    a = [x for x in trades[cand] if x[0] in hs]
                    b = [x for x in trades[cur] if x[0] in hs]
                    sa, sb = _stats(a), _stats(b)
                    t = _paired_t(a, b, hd)
                    good = bool(sa["avg_r"] is not None and sb["avg_r"] is not None
                                and sa["avg_r"] >= sb["avg_r"] + GAP_R and sa["total_r"] >= sb["total_r"]
                                and t is not None and t >= MIN_T)
                    row["halves"][h] = {"candidate": sa, "current": sb, "t": t, "ok": good}
                    ok = ok and good
                row["pass"] = ok
                row["gain"] = round(min(row["halves"][h]["candidate"]["avg_r"] - row["halves"][h]["current"]["avg_r"]
                                        for h in halves), 4) if all(
                    row["halves"][h]["candidate"]["avg_r"] is not None and row["halves"][h]["current"]["avg_r"] is not None
                    for h in halves) else None
                pairs.append(row)
    return {"pairs": pairs, "n_signals": len(evs), "split_ms": split, "from_ms": ts[0],
            "coins": sorted({e["symbol"] for e in evs})}


def dry_run(n: int = 10, coins: int = 12) -> Dict[str, Any]:
    import exit8h_recheck_test as er
    import shock_15m_test as s15
    import tp_ladder_test as tl
    runs_with_pass = 0
    for s in range(n):
        evs = []
        for sym, m15 in s15.simulate15(s, coins=coins).items():
            evs += scan(m15, sym, {}, signal_fn=tl.random_signal(s), h8_fn=er.random_h8(s))
        res = judge(evs)
        runs_with_pass += any(p["pass"] for p in res["pairs"])
    return {"runs": n, "runs_with_any_pass": runs_with_pass}


# ── the state machine (pure) ─────────────────────────────────────────────────
def empty_state() -> Dict[str, Any]:
    return {"active": {"testnet": {}, "mainnet": {}}, "changes": [], "pending": None, "notified": []}


def current(state: Dict[str, Any], net: str, param: str) -> Any:
    return (state.get("active") or {}).get(net, {}).get(param, MENU[param]["live"])


def settings(state: Optional[Dict[str, Any]], net: str) -> Dict[str, Any]:
    """The values the bot should use on `net` (the live defaults where unchanged)."""
    st = state or empty_state()
    return {p: current(st, net, p) for p in MENU}


def apply_to_conf(conf: Dict[str, Any], state: Optional[Dict[str, Any]], net: str) -> Dict[str, Any]:
    """Only the settings auto-tune has CHANGED on `net` are put in the conf;
    everything else stays as the Vercel env sets it."""
    act = ((state or {}).get("active") or {}).get(net) or {}
    out = dict(conf)
    if "reentry_gap_h" in act:
        out["reentry_gap_h"] = float(act["reentry_gap_h"])
    if "hold_days" in act:
        out["hold_ms"] = int(act["hold_days"]) * 24 * HOUR_MS
    if "shock" in act:
        out["shock_mode"] = act["shock"]
    if act:
        out["tuned"] = dict(act)
    return out


def _last_change(state: Dict[str, Any], net: str) -> Optional[Dict[str, Any]]:
    ch = [c for c in state.get("changes") or [] if c["net"] == net]
    return ch[-1] if ch else None


def next_close(now_ms: int) -> int:
    """The next weekly close (Monday 00:00 UTC), or the monthly close if it is within 3 days."""
    import streak_pause_test as sp
    return sp.until(now_ms)


def _passing(verdict: Dict[str, Any], net_state: Dict[str, Any], state: Dict[str, Any], net: str) -> List[Dict]:
    out = []
    for p in (verdict or {}).get("pairs") or []:
        if p.get("pass") and p["param"] in MENU and p["candidate"] in MENU[p["param"]]["values"] \
                and p["current"] == current(state, net, p["param"]):
            out.append(p)
    return sorted(out, key=lambda p: -(p.get("gain") or 0))


def on_verdict(state: Dict[str, Any], verdict: Dict[str, Any], now_ms: int, *, enabled: bool) -> List[Dict]:
    """A new weekly replay: maybe start one testnet change."""
    actions: List[Dict] = []
    cands = _passing(verdict, {}, state, "testnet")
    if not cands:
        actions.append({"kind": "no_change", "text": "weekly replay: no setting beat the active one on testnet"})
        return actions
    best = cands[0]
    last = _last_change(state, "testnet")
    if last and now_ms - last["at_ms"] < COOLDOWN_D * DAY_MS:
        actions.append({"kind": "cooldown", "text": f"{best['param']} -> {best['candidate']} passed, but testnet changed "
                                                   f"less than {COOLDOWN_D} days ago - waiting"})
        return actions
    if not enabled:
        actions.append({"kind": "would_apply", "text": f"{best['param']} -> {best['candidate']} passed (HL_AUTO_TUNE "
                                                      f"is off: nothing applied)"})
        return actions
    frm = current(state, "testnet", best["param"])
    state["active"]["testnet"][best["param"]] = best["candidate"]
    state["changes"].append({"net": "testnet", "param": best["param"], "from": frm, "to": best["candidate"],
                             "at_ms": now_ms, "reverted": False, "promoted": False, "gain": best.get("gain")})
    actions.append({"kind": "testnet_applied", "param": best["param"], "from": frm, "to": best["candidate"],
                    "text": f"TESTNET now uses {MENU[best['param']]['name']} = {best['candidate']} (was {frm}); "
                            f"replay: +{best.get('gain')}R per trade in the worse half"})
    return actions


def _mean(xs: Sequence[float]) -> Optional[float]:
    return sum(xs) / len(xs) if xs else None


def live_split(book_rows: Dict[str, Dict[str, Any]], at_ms: int) -> Tuple[List[float], List[float]]:
    """R of the book's closed traded trades filled since `at_ms`, and the 30 before."""
    done = sorted((r for r in (book_rows or {}).values() if isinstance(r, dict) and r.get("r_mult") is not None
                   and r.get("filled_ms")), key=lambda r: int(r["filled_ms"]))
    since = [float(r["r_mult"]) for r in done if int(r["filled_ms"]) >= at_ms]
    before = [float(r["r_mult"]) for r in done if int(r["filled_ms"]) < at_ms][-BEFORE_N:]
    return since, before


def _promotion_evidence(state: Dict[str, Any], c: Optional[Dict[str, Any]], testnet_book: Dict[str, Any],
                        verdict: Dict[str, Any], now_ms: int) -> Tuple[bool, str, List[float]]:
    """The same evidence gate for scheduling and applying a mainnet change."""
    if not c or c.get("reverted") or c.get("promoted"):
        return False, "no current testnet trial", []
    p, to, at_ms = c.get("param"), c.get("to"), c.get("at_ms")
    if (not isinstance(p, str) or p not in MENU or to not in MENU[p]["values"]
            or type(at_ms) is not int or now_ms - at_ms < TESTNET_WAIT_D * DAY_MS
            or current(state, "testnet", p) != to):
        return False, "testnet trial is no longer eligible", []
    frm = current(state, "mainnet", p)
    if frm == to:
        return False, "mainnet already uses the candidate", []
    received = verdict.get("received_ms") if isinstance(verdict, dict) else None
    if (type(received) is not int or received < at_ms
            or not 0 <= now_ms - received <= PROMOTE_VERDICT_MAX_AGE_D * DAY_MS):
        return False, "latest replay is missing, stale, or predates the testnet trial", []
    pairs = verdict.get("pairs")
    if not isinstance(pairs, list) or not any(
            isinstance(row, dict) and row.get("pass") is True and row.get("param") == p
            and row.get("candidate") == to and row.get("current") == frm for row in pairs):
        return False, "latest replay no longer passes for this candidate and mainnet baseline", []
    try:
        since, before = live_split(testnet_book, at_ms)
        live_ok = (len(since) >= MIN_LIVE_PROMOTE and all(math.isfinite(r) for r in since + before)
                   and (not before or _mean(since) >= _mean(before) - PROMOTE_SLACK_R))
    except (TypeError, ValueError, OverflowError):
        live_ok = False
    if not live_ok:
        return False, "testnet trade evidence no longer passes", []
    return True, "", since


def tick(state: Dict[str, Any], books: Dict[str, Dict[str, Any]], drift: Dict[str, bool], verdict: Dict[str, Any],
         now_ms: int, *, enabled: bool, mainnet_allowed: bool) -> List[Dict]:
    """Daily: reverts, the mainnet schedule, and promotion at the weekly / monthly close."""
    actions: List[Dict] = []
    if not enabled:
        return actions
    # 1) reverts
    for net in ("testnet", "mainnet"):
        c = _last_change(state, net)
        if not c or c["reverted"]:
            continue
        since, before = live_split(books.get(net) or {}, c["at_ms"])
        bad_drift = bool(drift.get(net))
        bad_live = len(since) >= MIN_LIVE_REVERT and before and _mean(since) < _mean(before) - REVERT_R
        if bad_drift or bad_live:
            state["active"][net][c["param"]] = c["from"]
            c["reverted"] = True
            c["reverted_ms"] = now_ms
            if state.get("pending") and state["pending"].get("param") == c["param"]:
                state["pending"] = None
            why = "the drift alarm tripped" if bad_drift else (
                f"its {len(since)} live trades average {_mean(since):+.2f}R vs {_mean(before):+.2f}R before")
            actions.append({"kind": "reverted", "net": net, "param": c["param"], "to": c["from"],
                            "text": f"{net.upper()} reverted {MENU[c['param']]['name']} to {c['from']}: {why}"})
    # 2) schedule mainnet after 14 good days on testnet
    c = _last_change(state, "testnet")
    testnet_book = books.get("testnet") or {}
    if not state.get("pending"):
        eligible, _, since = _promotion_evidence(state, c, testnet_book, verdict, now_ms)
        if eligible:
            when = next_close(now_ms)
            frm = current(state, "mainnet", c["param"])
            state["pending"] = {"param": c["param"], "from": frm, "to": c["to"], "eligible_ms": when,
                                "from_testnet_ms": c["at_ms"]}
            actions.append({"kind": "mainnet_scheduled", "param": c["param"], "to": c["to"], "eligible_ms": when,
                            "text": f"MAINNET scheduled: {MENU[c['param']]['name']} = {c['to']} at the next close "
                                    f"({datetime.fromtimestamp(when / 1000, timezone.utc):%a %d %b %H:%M} UTC); testnet "
                                    f"{len(since)} trades since the change avg {_mean(since):+.2f}R"
                                    + ("" if mainnet_allowed else " - HL_AUTO_TUNE_MAINNET is off: it will NOT apply")})
    # 3) revalidate at application time, including after waiting behind either gate
    pend = state.get("pending")
    if pend and now_ms >= pend["eligible_ms"]:
        last_m = _last_change(state, "mainnet")
        p = pend.get("param")
        eligible, reason, _ = _promotion_evidence(state, c, testnet_book, verdict, now_ms)
        if (not c or (p, pend.get("to"), pend.get("from_testnet_ms"))
                != (c.get("param"), c.get("to"), c.get("at_ms"))):
            eligible, reason = False, "queued change no longer matches the current testnet trial"
        elif isinstance(p, str) and p in MENU and pend.get("from") != current(state, "mainnet", p):
            eligible, reason = False, "queued mainnet baseline is missing or changed"
        if not eligible:
            state["pending"] = None
            actions.append({"kind": "mainnet_canceled", "param": p,
                            "text": f"MAINNET queued change canceled: {reason}; nothing applied"})
        elif not mainnet_allowed:
            key = f"locked:{p}:{pend['to']}:{pend['eligible_ms']}"
            if key not in state.setdefault("notified", []):
                state["notified"].append(key)
                actions.append({"kind": "mainnet_locked", "text": f"MAINNET ready for {MENU[p]['name']} = "
                                                                 f"{pend['to']} but HL_AUTO_TUNE_MAINNET is off - not applied"})
        elif last_m and now_ms - last_m["at_ms"] < COOLDOWN_D * DAY_MS:
            pass                                          # wait for the mainnet cooldown
        else:
            frm = current(state, "mainnet", p)
            state["active"]["mainnet"][p] = pend["to"]
            state["changes"].append({"net": "mainnet", "param": p, "from": frm, "to": pend["to"],
                                     "at_ms": now_ms, "reverted": False, "promoted": True})
            c["promoted"] = True
            state["pending"] = None
            actions.append({"kind": "mainnet_applied", "param": p, "from": frm, "to": pend["to"],
                            "text": f"MAINNET now uses {MENU[p]['name']} = {pend['to']} (was {frm})"})
    state["notified"] = (state.get("notified") or [])[-50:]
    return actions


def render(verdict: Dict[str, Any]) -> str:
    L = [f"🧪 Auto-tune weekly replay · {verdict.get('n_signals', 0)} signals, {len(verdict.get('coins') or [])} coins"]
    for p in verdict.get("pairs") or []:
        if p["current"] != MENU[p["param"]]["live"]:
            continue
        h = p["halves"]
        L.append(f"{'✅' if p['pass'] else '❌'} {MENU[p['param']]['name']}: {p['candidate']} vs {p['current']} · "
                 + " | ".join(f"{k} {h[k]['candidate']['avg_r']}R vs {h[k]['current']['avg_r']}R t {h[k]['t']}"
                              for k in ("older", "recent")))
    L.append(f"Rule: both halves, +{GAP_R}R per trade, total R not lower, per-day t >= {MIN_T:g}.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="auto_tune")
    ap.add_argument("--days", type=int, default=900)
    ap.add_argument("--post", action="store_true", help="send the verdict to the app (APP_URL + CRON_SECRET)")
    ap.add_argument("--dry-run", type=int, default=0)
    args = ap.parse_args(argv)
    if args.dry_run:
        print(dry_run(args.dry_run))
        return 0
    import app as appmod
    import scalp_compare as sc
    import tao_case_1d_test as tc
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    try:
        fg = tc.fetch_fear_greed()
    except Exception:                                    # noqa: BLE001
        fg = {}
    evs = []
    for sym in appmod.SCAN_SYMBOLS:
        got = sc.fetch_15m({sym: appmod.SYMBOLS[sym]}, args.days + 45, log=log)
        if sym in got:
            evs += scan(got[sym], sym, fg)
        log(f"  {sym}: scanned")                         # no results in the public log
    verdict = judge(evs)
    if not args.post:
        print(render(verdict))
        return 0
    import requests
    url = os.getenv("APP_URL", "").rstrip("/") + "/api/hl/autotune/verdict"
    try:
        r = requests.post(url, json=verdict, headers={"x-cron-secret": os.getenv("CRON_SECRET", "")}, timeout=60)
        ok = r.status_code == 200
    except Exception:                                    # noqa: BLE001 - never print the URL
        ok = False
    print(f"signals replayed: {verdict['n_signals']}; verdict posted: {'yes' if ok else 'NO'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
