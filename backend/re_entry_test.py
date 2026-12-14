"""
Skip a new 1D trade on a coin whose last trade the same way closed very
recently? A pre-registered test (written Dec 14 2026, before any run).

Why (owner): a new trade opened in the same direction as one on the same coin
that closed yesterday can be caught by a reversal candle that hits its stop.

The trades, as the LIVE book takes them: every 1D signal at strength >= 62 on
every scan coin, on EVERY daily close (live has no per-coin cooldown: a coin is
only busy while its order is pending or its trade is open), the engine's entry
(filled within 24 hours, else cancelled) / stop / targets, thirds off, stop to
entry after TP1, half15 fast-drop exit, the 8H early exit (close all, as live),
7 days max, costs - walked on 15-MINUTE candles. One trade per coin at a time
(either direction), as live's COIN_BUSY.
  LIVE  every pick taken
  R1    skip if the last trade on this coin the SAME way closed (stop, target,
        8H exit or 7-day close) within 24 hours before the order
  R2    the same within 48 hours
  R3    skip if that last trade hit TP2 or TP3 and closed within 48 hours
        (the move may be used up)
  R4    skip if that last trade was stopped out BEFORE TP1 within 48 hours
        (the market already went against it)
A skipped pick is not a trade: the coin stays free, so a later pick can be
taken. Unfilled orders are not trades and do not count as "the last trade".
Halves: OLDER / RECENT picks (split at LIVE's median order day).

A RULE IS ADOPTED only if, in BOTH halves: it skipped >= 15 trades AND its avg
R per trade >= LIVE's + 0.03 AND the trades it skipped are worse than the ones
it kept (Welch t >= 2) AND its avg R beats >= 90% of 200 books that skip the
SAME share of picks at random (with the same busy-coin rule). If more than one
passes, the one with the better worse-half avg R is named. Context: skipped
trades' avg R, full losses, drawdown. R is per trade at full size (the live
crowd sizing is not applied). Coins move together, so treat a borderline pass
with care.

Before the real run: a dry run on random-walk prices with random signals.

    python -m re_entry_test --days 900
    python -m re_entry_test --dry-run 10
"""
from __future__ import annotations

import bisect
import math
import random
import sys
from typing import Callable, Dict, List, Optional, Sequence

import be_rule_test as bt
import exit8h_recheck_test as er
import reversal_1d_test as rv
import shock_15m_test as s15
import tao_case_1d_test as tc

DAY_MS, M15, HOUR = bt.DAY_MS, s15.M15, 3_600_000
KEY = "FULL"                                             # the live 8H exit
RULES = ("R1", "R2", "R3", "R4")
WINDOW_H = {"R1": 24, "R2": 48, "R3": 48, "R4": 48}
MIN_SKIPS, GAP_R, MIN_T, RAND_N, RAND_Q = 15, 0.03, 2.0, 200, 0.9
DRY_COINS = 12


def scan(m15: Sequence[Dict], sym: str, fg: Dict[int, int], *, signal_fn: Callable = tc.signal_at,
         h8_fn: Callable = er.signal_8h) -> List[Dict]:
    """Every daily close with a 62+ signal, walked as if placed (no cooldown).
    `end` = when the coin is free again (trade closed, or the order expired)."""
    daily = s15.daily_from_15m(m15)
    h8 = er.h8_bars(m15)
    h8_end = {int(b["timestamp"]) + er.H8: i for i, b in enumerate(h8)}
    cache: Dict = {}
    starts = [int(b["timestamp"]) for b in m15]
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
        w = er.walk(d, entry, stop, tps, m15[j0:j0 + er.FILL_B + er.HOLD_B], "FULL", flip)
        if w["result"] in ("skip", "pending"):
            continue
        order = ts + DAY_MS
        end = order + (w["bars"] if "r" in w else er.FILL_B) * M15
        out.append({"symbol": sym, "ts": ts, "direction": d, "strength": s, "end": end, KEY: w})
    return out


def blocks(rule: str, prev: Optional[Dict], e: Dict) -> bool:
    """Does `rule` skip pick `e`, given the coin's last filled trade `prev`?"""
    if rule == "LIVE" or prev is None or prev["direction"] != e["direction"]:
        return False
    if e["ts"] + DAY_MS - prev["end"] > WINDOW_H[rule] * HOUR:
        return False
    w = prev[KEY]
    if rule == "R3":
        return len(w.get("tp_bars") or []) >= 2
    if rule == "R4":
        return w["result"] == "stop" and not w.get("tp_bars")
    return True


def book(evs: Sequence[Dict], rule: str, rnd: Optional[random.Random] = None, p: float = 0.0):
    """Chronological per coin: returns (taken filled trades, skipped filled trades).
    With `rnd`, picks are skipped at random with chance `p` instead of by rule."""
    taken, skipped = [], []
    by: Dict[str, List[Dict]] = {}
    for e in evs:
        by.setdefault(e["symbol"], []).append(e)
    for lst in by.values():
        free, prev = -1, None
        for e in sorted(lst, key=lambda x: x["ts"]):
            order = e["ts"] + DAY_MS
            if order < free:
                continue                                 # COIN_BUSY
            skip = (rnd.random() < p) if rnd is not None else blocks(rule, prev, e)
            if skip:
                if "r" in e[KEY]:
                    skipped.append(e)
                continue
            free = e["end"]
            if "r" in e[KEY]:
                taken.append(e)
                prev = e
    return taken, skipped


def welch_t(a: Sequence[float], b: Sequence[float]) -> Optional[float]:
    if len(a) < 2 or len(b) < 2:
        return None
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    va = sum((x - ma) ** 2 for x in a) / (len(a) - 1)
    vb = sum((x - mb) ** 2 for x in b) / (len(b) - 1)
    se = math.sqrt(va / len(a) + vb / len(b))
    return round((ma - mb) / se, 2) if se > 0 else None


def _avg(lst: Sequence[Dict]) -> Optional[float]:
    return sum(e[KEY]["r"] for e in lst) / len(lst) if lst else None


def judge(evs: List[Dict], seed: int = 13) -> Dict:
    if not evs:
        return {"halves": {}, "adopt": None, "coins": [], "split": None, "from": None, "n": 0}
    live, _ = book(evs, "LIVE")
    ts = sorted(e["ts"] for e in live) or sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    side = {"older": lambda e: e["ts"] < split, "recent": lambda e: e["ts"] >= split}
    books = {r: book(evs, r) for r in RULES}
    halves: Dict[str, Dict] = {}
    for h, f in side.items():
        lv = [e for e in live if f(e)]
        row = {"LIVE": s15.stats(lv, KEY), "rules": {}}
        for k, r in enumerate(RULES):
            kept = [e for e in books[r][0] if f(e)]
            skip = [e for e in books[r][1] if f(e)]
            st = s15.stats(kept, KEY)
            t = welch_t([e[KEY]["r"] for e in kept], [e[KEY]["r"] for e in skip])
            beat = None
            if skip and kept:
                p = len(skip) / (len(skip) + len(kept))
                rnd = random.Random(f"{seed}:{h}:{r}")
                rand = []
                for _ in range(RAND_N):
                    a = _avg([e for e in book(evs, "LIVE", rnd, p)[0] if f(e)])
                    if a is not None:
                        rand.append(a)
                if rand:
                    beat = round(sum(1 for x in rand if st["avg_r"] > x) / len(rand), 2)
            ok = bool(len(skip) >= MIN_SKIPS and st["avg_r"] is not None and row["LIVE"]["avg_r"] is not None
                      and st["avg_r"] >= row["LIVE"]["avg_r"] + GAP_R and t is not None and t >= MIN_T
                      and beat is not None and beat >= RAND_Q)
            row["rules"][r] = {"kept": st, "skipped": s15.stats(skip, KEY), "t": t, "beat": beat, "ok": ok}
        halves[h] = row
    passed = [r for r in RULES if all(halves[h]["rules"][r]["ok"] for h in halves)]
    best = max(passed, key=lambda r: min(halves[h]["rules"][r]["kept"]["avg_r"] for h in halves)) if passed else None
    return {"halves": halves, "adopt": best, "coins": sorted({e["symbol"] for e in evs}), "split": split,
            "from": ts[0], "n": len(live)}


def dry_run(n: int = 10) -> Dict:
    import tp_ladder_test as tl
    passes = {r: 0 for r in RULES}
    skips = 0
    for s in range(n):
        evs = []
        for sym, m15 in s15.simulate15(s, coins=DRY_COINS).items():
            evs += scan(m15, sym, {}, signal_fn=tl.random_signal(s), h8_fn=er.random_h8(s))
        res = judge(evs)
        for r in RULES:
            passes[r] += bool(res["halves"]) and all(res["halves"][h]["rules"][r]["ok"] for h in res["halves"])
        skips += sum(res["halves"][h]["rules"]["R2"]["skipped"]["n"] for h in res["halves"])
    return {"runs": n, "passes": passes, "R2_skipped_per_run": round(skips / n) if n else 0}


def _s(st: Dict) -> str:
    if not st["n"]:
        return "none"
    return (f"{st['n']} · avg {st['avg_r']:+.3f}R · total {st['total_r']:+.0f}R · full losses "
            f"{st['full_loss_pct']}% · max DD {st['max_dd']}R")


NAMES = {"R1": "same way closed <24h ago", "R2": "same way closed <48h ago",
         "R3": "same way hit TP2/TP3 <48h ago", "R4": "same way stopped before TP1 <48h ago"}


def render_telegram(res: Dict) -> str:
    L = ["🔁 Skip a re-entry on a coin that just closed the same way? (pre-registered, 15m candles)",
         f"1D 62+ engine trades as live takes them (no cooldown, one trade per coin at a time): {res['n']}, "
         f"{len(res['coins'])} coins from {bt._d(res['from'])} · engine levels, thirds, stop to entry after TP1, "
         f"half15, 8H exit, 7 days max, costs · halves split {bt._d(res['split'])}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L.append("")
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm}")
        L.append(f"  LIVE · every pick: {_s(e['LIVE'])}")
        for r in RULES:
            x = e["rules"][r]
            beat = "-" if x["beat"] is None else f"{int(100 * x['beat'])}%"
            L.append(f"  {r} · skip if {NAMES[r]}")
            L.append(f"     kept: {_s(x['kept'])}")
            L.append(f"     skipped: {_s(x['skipped'])} · kept vs skipped t {x['t']} · beats {beat} of random"
                     + (" ✅" if x["ok"] else " ❌"))
        L.append("")
    L.append("Verdict: " + (f"ADD {res['adopt']} (skip if {NAMES[res['adopt']]}) ✅" if res["adopt"]
                            else "no re-entry rule ❌ (keep live as it is)"))
    L.append(f"Rule fixed before the run, in BOTH halves: ≥ {MIN_SKIPS} skipped, avg R ≥ live's + {GAP_R:g}, "
             f"skipped worse than kept (t ≥ {MIN_T:g}), beats {int(RAND_Q * 100)}% of random skips of the same "
             "share. Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="re_entry_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=900)
    ap.add_argument("--telegram", action="store_true")
    ap.add_argument("--dry-run", type=int, default=0)
    args = ap.parse_args(argv)
    if args.dry_run:
        print(dry_run(args.dry_run))
        return 0
    import app as appmod
    import entry_exit_compare as ee
    import scalp_compare as sc
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    try:
        fg = tc.fetch_fear_greed()
    except Exception:                                    # noqa: BLE001
        fg = {}
    evs = []
    for sym in appmod.SCAN_SYMBOLS:                      # one coin at a time: 15m history is large
        got = sc.fetch_15m({sym: appmod.SYMBOLS[sym]}, args.days + 45, log=log)
        if sym in got:
            evs += scan(got[sym], sym, fg)
        log(f"  {sym}: scanned")                         # no results in the public log
    res = judge(evs)
    text = render_telegram(res)
    if args.telegram:
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"coins replayed: {len(res['coins'])}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
