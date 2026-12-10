"""
Smaller size when the book is crowded one way? A pre-registered test (written
Dec 10 2026, before any run).

Why (owner): cap_miss_test showed up to 33 picks open one way at once - one big
bet - but a hard cap skipped the trend phases that make the money. So every
pick is still taken; only its size shrinks with the crowd:
  size = min(1, K / n)   n = picks waiting/open in that direction INCLUDING
                         this one when its order goes in (strongest first on
                         the same day); the size is fixed for the trade's life.
  LIVE      every pick full size (as live: engine levels, thirds, stop to
            entry after TP1, half15 fast-drop exit, 7 days max, costs)
  SCALE3    K = 3
  SCALE5    K = 5
The trades: cap_miss_test's population (1D 62+, all scan coins, 15m candles).
Halves: OLDER / RECENT signals. R below = R at full size, so a half-size
trade's -1R stop counts -0.5R.

A SCALE IS ADOPTED only if, in BOTH halves: its max drawdown <= 80% of LIVE's
AND its R per unit of risk (sum size*R / sum size) >= LIVE's avg R - 0.01 AND
its drawdown is lower than 90% of 200 runs that hand the SAME sizes to the
trades at random (smaller sizes alone shrink a drawdown; the crowd rule has to
beat that). If both pass, the one with the better worse-half R per unit is
named. Coins move together, so treat a borderline pass with care.

Before the real run: a dry run on random-walk prices with random signals.

    python -m crowd_size_test --days 900
    python -m crowd_size_test --dry-run 10
"""
from __future__ import annotations

import random
import sys
from typing import Dict, List, Sequence

import be_rule_test as bt
import cap_miss_test as cm
import shock_15m_test as s15

DAY_MS, M15, FILL_B = bt.DAY_MS, s15.M15, s15.FILL_B
SCALES = {"SCALE3": 3, "SCALE5": 5}
DD_MAX, R_TOL, RAND_N, RAND_Q = 0.8, 0.01, 200, 0.9


def sizes(evs: Sequence[Dict], k: int) -> List[float]:
    order = sorted(range(len(evs)), key=lambda i: (evs[i]["ts"], -evs[i]["strength"], evs[i]["symbol"]))
    out = [1.0] * len(evs)
    active: Dict[str, List[int]] = {"LONG": [], "SHORT": []}
    for i in order:
        e = evs[i]
        start = e["ts"] + DAY_MS
        for d in active:
            active[d] = [end for end in active[d] if end > start]
        n = len(active[e["direction"]]) + 1
        out[i] = min(1.0, k / n)
        active[e["direction"]].append(start + int(e["H15"].get("bars") or FILL_B) * M15)
    return out


def curve(evs: Sequence[Dict], w: Sequence[float]) -> Dict:
    rows = sorted((e["ts"] + DAY_MS + e["H15"]["bars"] * M15, wi * e["H15"]["r"], wi)
                  for e, wi in zip(evs, w) if "r" in e["H15"])
    eq = peak = dd = 0.0
    for _, r, _ in rows:
        eq += r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    tw = sum(x[2] for x in rows)
    losses = [r for _, r, _ in rows if r <= 0]
    return {"n": len(rows), "total_r": round(sum(r for _, r, _ in rows), 1), "max_dd": round(dd, 1),
            "per_unit": round(sum(r for _, r, _ in rows) / tw, 3) if tw else None,
            "avg_size": round(tw / len(rows), 2) if rows else None,
            "worst_loss": round(min(losses), 2) if losses else None}


def half_eval(evs: Sequence[Dict], w: Dict[str, List[float]], idx: Sequence[int], seed: int) -> Dict:
    sub = [evs[i] for i in idx]
    st = {"LIVE": curve(sub, [1.0] * len(sub))}
    base = st["LIVE"]
    rnd = random.Random(seed)
    ok, beat = {}, {}
    for v in SCALES:
        ws = [w[v][i] for i in idx]
        st[v] = curve(sub, ws)
        rand = []
        for _ in range(RAND_N):
            sh = ws[:]
            rnd.shuffle(sh)
            rand.append(curve(sub, sh)["max_dd"])
        beat[v] = round(sum(1 for x in rand if st[v]["max_dd"] < x) / len(rand), 2)
        ok[v] = bool(base["max_dd"] > 0 and st[v]["per_unit"] is not None and base["per_unit"] is not None
                     and st[v]["max_dd"] <= DD_MAX * base["max_dd"]
                     and st[v]["per_unit"] >= base["per_unit"] - R_TOL and beat[v] >= RAND_Q)
    return {"stats": st, "ok": ok, "beat": beat}


def judge(evs: List[Dict], seed: int = 11) -> Dict:
    if not evs:
        return {"halves": {}, "adopt": None, "coins": [], "split": None, "from": None, "n": 0}
    w = {v: sizes(evs, k) for v, k in SCALES.items()}
    ts = sorted(e["ts"] for e in evs)
    split = ts[len(ts) // 2]
    halves = {"older": half_eval(evs, w, [i for i, e in enumerate(evs) if e["ts"] < split], seed),
              "recent": half_eval(evs, w, [i for i, e in enumerate(evs) if e["ts"] >= split], seed + 1)}
    passed = [v for v in SCALES if all(h["ok"][v] for h in halves.values())]
    adopt = max(passed, key=lambda v: min(h["stats"][v]["per_unit"] for h in halves.values())) if passed else None
    return {"halves": halves, "adopt": adopt, "coins": sorted({e["symbol"] for e in evs}), "split": split,
            "from": ts[0], "n": len(evs)}


def dry_run(n: int = 10) -> Dict:
    import tp_ladder_test as tl
    passes = {v: 0 for v in SCALES}
    for s in range(n):
        evs = []
        for sym, m15 in s15.simulate15(s).items():
            evs += cm.scan(m15, sym, {}, signal_fn=tl.random_signal(s))
        res = judge(evs)
        if res["halves"]:
            for v in SCALES:
                passes[v] += all(h["ok"][v] for h in res["halves"].values())
    return {"runs": n, "passes": passes}


def _s(st: Dict) -> str:
    if not st["n"]:
        return "no trades"
    return (f"{st['n']} · total {st['total_r']:+.0f}R · R per unit risk {st['per_unit']:+.3f} · avg size "
            f"{st['avg_size']} · worst trade {st['worst_loss']}R · max DD {st['max_dd']}R")


def render_telegram(res: Dict) -> str:
    L = ["⚖️ Smaller size when crowded one way (pre-registered, 15m candles)",
         f"1D 62+ engine trades: {res['n']}, {len(res['coins'])} coins from {bt._d(res['from'])} · as live incl. "
         f"half15 · size = min(1, K ÷ picks open that way) · R at full size · halves split {bt._d(res['split'])}"]
    if not res["halves"]:
        return "\n".join(L + ["no trades"])
    L.append("")
    for h, nm in (("older", "older half"), ("recent", "recent half")):
        e = res["halves"][h]
        L.append(f"━━ {nm}")
        L.append(f"  LIVE · full size: {_s(e['stats']['LIVE'])}")
        for v, k in SCALES.items():
            L.append(f"  {v} · full size up to {k} open: {_s(e['stats'][v])} · DD beats "
                     f"{int(100 * e['beat'][v])}% of random sizings" + (" ✅" if e["ok"][v] else " ❌"))
        L.append("")
    L.append("Verdict: " + (f"ADD {res['adopt']} ✅" if res["adopt"] else "keep full size ❌"))
    L.append(f"Rule fixed before the run, in BOTH halves: DD ≤ {int(DD_MAX * 100)}% of live, R per unit risk ≥ "
             f"live − {R_TOL:g}, DD lower than {int(RAND_Q * 100)}% of the same sizes handed out at random. "
             "Coins move together.")
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="crowd_size_test", description=__doc__.split("\n\n")[0])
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
            evs += cm.scan(got[sym], sym, fg)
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
