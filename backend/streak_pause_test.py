"""
After a run of target hits one way, pause new trades that way until the
weekly close? A pre-registered test (written Dec 12 2026, before any run).

Why (owner): when many trades in one direction hit their targets, the move is
stretched; the next day's picks in the same direction come in late (HYPE SHORT,
Dec 6: entered after the drop, cut near the top). Idea: after such a run, take
no new trades that way until the next weekly close - or the monthly close, if
it is within 3 days - has confirmed the trend.

The trades: exit8h_recheck_test's population - every 1D signal at strength
>= 62, all scan coins, one per coin per direction per 7 days, the engine's
entry (filled within 24 hours) / stop / targets, thirds off, stop to entry
after TP1, half15 fast-drop exit, the 8H early exit (close all, as live),
7 days max, costs - walked on 15-MINUTE candles.
  LIVE    every pick taken
  PAUSE   at a pick's order time (its day close) T: if, at some moment t <= T,
          at least 3 trades this book TOOK in the same direction had hit TP1
          (or better) within the 3 days up to t, and T is before t's "until",
          the pick is skipped. until = the 1st-of-month close (00:00 UTC =
          8 AM SGT) if it is within 3 days of t, else the next Monday 00:00
          UTC weekly close. The other direction is not affected. Skipped picks
          are not trades, so they do not count towards a later run.
Halves: OLDER / RECENT picks.

PAUSE IS ADOPTED only if, in BOTH halves: it skipped >= 15 trades AND its avg
R per trade >= LIVE's + 0.03 AND the skipped trades are worse than the kept
ones (Welch t >= 2) AND its avg R beats >= 90% of 200 runs that skip the SAME
number of trades at random. Context: skipped trades' avg R, full losses,
drawdown. R is per trade at full size (the live crowd sizing is not applied).
Coins move together, so treat a borderline pass with care.

Before the real run: a dry run on random-walk prices with random signals.

    python -m streak_pause_test --days 900
    python -m streak_pause_test --dry-run 10
"""
from __future__ import annotations

import math
import random
import sys
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence

import be_rule_test as bt
import exit8h_recheck_test as er
import shock_15m_test as s15

DAY_MS, M15 = bt.DAY_MS, s15.M15
RUN_N, RUN_DAYS, MONTH_NEAR_D = 3, 3, 3
MIN_SKIPS, GAP_R, MIN_T, RAND_N, RAND_Q = 15, 0.03, 2.0, 200, 0.9
DRY_COINS = 30
KEY = "FULL"                                             # the live 8H exit


def next_weekly(t: int) -> int:
    """The first Monday 00:00 UTC strictly after t (1970-01-05 was a Monday)."""
    d = t // DAY_MS
    k = (d - 4) % 7                                      # days since the last Monday
    nxt = (d - k + 7) * DAY_MS
    return nxt if nxt > t else nxt + 7 * DAY_MS


def next_monthly(t: int) -> int:
    dt = datetime.fromtimestamp(t / 1000, timezone.utc)
    y, m = (dt.year + 1, 1) if dt.month == 12 else (dt.year, dt.month + 1)
    return int(datetime(y, m, 1, tzinfo=timezone.utc).timestamp() * 1000)


def until(t: int) -> int:
    mo = next_monthly(t)
    return mo if mo - t <= MONTH_NEAR_D * DAY_MS else next_weekly(t)


def tp1_ms(e: Dict) -> Optional[int]:
    b = e[KEY].get("tp1_bars")
    return e["ts"] + DAY_MS + int(b) * M15 if b else None


def paused(hits: Sequence[int], T: int) -> bool:
    """`hits`: sorted TP1 times (<= T) of taken trades in this direction."""
    lo = 0
    for j, h in enumerate(hits):
        while hits[lo] <= h - RUN_DAYS * DAY_MS:
            lo += 1
        if j - lo + 1 >= RUN_N and T < until(h):
            return True
    return False


def apply_pause(evs: Sequence[Dict]) -> List[bool]:
    """Which picks PAUSE takes (True) - chronological, strongest first on a day."""
    order = sorted(range(len(evs)), key=lambda i: (evs[i]["ts"], -evs[i].get("strength", 0), evs[i]["symbol"]))
    taken = [False] * len(evs)
    hit_times: Dict[str, List[int]] = {"LONG": [], "SHORT": []}
    for i in order:
        e = evs[i]
        T = e["ts"] + DAY_MS
        hs = sorted(h for h in hit_times[e["direction"]] if h <= T and h > T - 40 * DAY_MS)
        if paused(hs, T):
            continue
        taken[i] = True
        h = tp1_ms(e)
        if h is not None:
            hit_times[e["direction"]].append(h)
    return taken


def welch_t(a: Sequence[float], b: Sequence[float]) -> Optional[float]:
    if len(a) < 2 or len(b) < 2:
        return None
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    va = sum((x - ma) ** 2 for x in a) / (len(a) - 1)
    vb = sum((x - mb) ** 2 for x in b) / (len(b) - 1)
    se = math.sqrt(va / len(a) + vb / len(b))
    return round((ma - mb) / se, 2) if se > 0 else None


def half_eval(evs: Sequence[Dict], taken: Sequence[bool], idx: Sequence[int], seed: int) -> Dict:
    sub = [evs[i] for i in idx]
    kept = [evs[i] for i in idx if taken[i]]
    skip = [evs[i] for i in idx if not taken[i] and "r" in evs[i][KEY]]
    live, pause = s15.stats(sub, KEY), s15.stats(kept, KEY)
    skip_st = s15.stats(skip, KEY)
    t = welch_t([e[KEY]["r"] for e in kept if "r" in e[KEY]], [e[KEY]["r"] for e in skip])
    pool = [e[KEY]["r"] for e in sub if "r" in e[KEY]]
    rnd = random.Random(seed)
    beat = None
    if skip and len(skip) < len(pool) and pause["avg_r"] is not None:
        rand = []
        for _ in range(RAND_N):
            drop = set(rnd.sample(range(len(pool)), len(skip)))
            ks = [r for k, r in enumerate(pool) if k not in drop]
            rand.append(sum(ks) / len(ks))
        beat = round(sum(1 for x in rand if pause["avg_r"] > x) / len(rand), 2)
    ok = bool(len(skip) >= MIN_SKIPS and pause["avg_r"] is not None and live["avg_r"] is not None
              and pause["avg_r"] >= live["avg_r"] + GAP_R and t is not None and t >= MIN_T
              and beat is not None and beat >= RAND_Q)
    return {"live": live, "pause": pause, "skipped": skip_st, "t": t, "beat": beat, "ok": ok}


def judge(evs: List[Dict], seed: int = 13) -> Dict:
    if not evs:
        return {"halves": {}, "adopt": False, "coins": [], "split": None, "from": None, "n": 0}
    taken = apply_pause(evs)
    ts = sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    halves = {"older": half_eval(evs, taken, [i for i, e in enumerate(evs) if e["ts"] < split], seed),
              "recent": half_eval(evs, taken, [i for i, e in enumerate(evs) if e["ts"] >= split], seed + 1)}
    return {"halves": halves, "adopt": all(h["ok"] for h in halves.values()),
            "coins": sorted({e["symbol"] for e in evs}), "split": split, "from": ts[0], "n": len(evs)}


def dry_run(n: int = 10) -> Dict:
    import tp_ladder_test as tl
    passes = skips = 0
    for s in range(n):
        evs = []
        for sym, m15 in s15.simulate15(s, coins=DRY_COINS).items():   # enough coins for runs to happen
            evs += er.scan(m15, sym, {}, signal_fn=tl.random_signal(s), h8_fn=er.random_h8(s))
        res = judge(evs)
        passes += bool(res["halves"]) and res["adopt"]
        skips += sum(h["skipped"]["n"] for h in res["halves"].values())
    return {"runs": n, "passes": passes, "skipped_per_run": round(skips / n) if n else 0}


def _s(st: Dict) -> str:
    if not st["n"]:
        return "no trades"
    return (f"{st['n']} · avg {st['avg_r']:+.3f}R · total {st['total_r']:+.0f}R · full losses "
            f"{st['full_loss_pct']}% · max DD {st['max_dd']}R")


def render_telegram(res: Dict) -> str:
    L = ["⏸️ Pause a direction after a run of target hits (pre-registered, 15m candles)",
         f"1D 62+ engine trades: {res['n']}, {len(res['coins'])} coins from {bt._d(res['from'])} · as live: engine "
         f"levels, thirds, stop to entry after TP1, half15, 8H exit, 7 days max, costs · run = {RUN_N}+ taken trades "
         f"one way hitting TP1 within {RUN_DAYS} days → no new trades that way until the next weekly close "
         f"(monthly if within {MONTH_NEAR_D} days) · halves split {bt._d(res['split'])}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L.append("")
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm}")
        L.append(f"  LIVE · every pick: {_s(e['live'])}")
        L.append(f"  PAUSE · kept: {_s(e['pause'])}")
        beat = "-" if e["beat"] is None else f"{int(100 * e['beat'])}%"
        L.append(f"  skipped: {_s(e['skipped'])} · kept vs skipped t {e['t']} · beats {beat} of random skips"
                 + (" ✅" if e["ok"] else " ❌"))
        L.append("")
    L.append("Verdict: " + ("ADD the pause ✅" if res["adopt"] else "no pause ❌"))
    L.append(f"Rule fixed before the run, in BOTH halves: ≥ {MIN_SKIPS} skipped, avg R ≥ live's + {GAP_R:g}, "
             f"skipped worse than kept (t ≥ {MIN_T:g}), beats {int(RAND_Q * 100)}% of random skips of the same "
             "count. Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="streak_pause_test", description=__doc__.split("\n\n")[0])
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
    import tao_case_1d_test as tc
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    try:
        fg = tc.fetch_fear_greed()
    except Exception:                                    # noqa: BLE001
        fg = {}
    evs = []
    for sym in appmod.SCAN_SYMBOLS:                      # one coin at a time: 15m history is large
        got = sc.fetch_15m({sym: appmod.SYMBOLS[sym]}, args.days + 45, log=log)
        if sym in got:
            evs += er.scan(got[sym], sym, fg)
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
