"""
The 1D picks on Hyperliquid TESTNET, on their OWN account (owner, Nov 25 2026).

The 15m scalp keeps HYPERLIQUID_ACCOUNT_ADDRESS. The daily close picks trade
a second testnet account, so each book has its own record:
  HYPERLIQUID_1D_ACCOUNT_ADDRESS   the account (0x...)
  HYPERLIQUID_1D_AGENT_KEY         its API (agent) wallet key - can trade,
                                   cannot withdraw
  HL_1D_EXECUTE=1                  the switch (default OFF); "test" places
                                   ONE trade only (the first valid pick)
                                   and then just follows it
  HL_1D_RISK_USD                   $ lost at the stop, full size (default 30;
                                   10 until Nov 28 2026, owner: 3x the size)
  HL_1D_LEVERAGE                   leverage, capped by HL's max (default 5)
  HL_1D_MAX_EXPOSURE_USD           the book's total notional (default 5000)
The network is fixed here per book, whatever HYPERLIQUID_ENV says.
LIVE_TRADING_ENABLED and HL_KILL_SWITCH gate it like the rest.

A second, MAINNET book (owner, Dec 5 2026) runs the same picks the same way on
its own real-money account, beside the testnet book (which is unchanged). It
is OFF until BOTH switches are on, and has its own record and settings:
  HL_ALLOW_MAINNET=1                     the app-wide mainnet lock
  HL_1D_MAINNET_EXECUTE=1 | test         its switch ("test" = one trade)
  HYPERLIQUID_1D_MAINNET_ACCOUNT_ADDRESS / HYPERLIQUID_1D_MAINNET_AGENT_KEY
  HL_1D_MAINNET_RISK_USD / _LEVERAGE / _MAX_EXPOSURE_USD   (default as testnet)
  HL_1D_MAINNET_DAILY_LOSS_USD           no NEW trades once the last 24h of
                                         closed trades lost this much
                                         (default 3x the risk per trade)
The owner can also pause new mainnet trades and close a position from the
mainnet dashboard (dashboard/mainnet.html).

Each 1D pick is traded as the tracker trades it:
  * a resting limit at the engine entry, with the stop and the LAST target
    attached (they activate on the fill, so a fill is never without a stop);
  * on the fill, TP1 and TP2 as reduce-only limits for a third each;
  * after TP1 the stop moves to entry (the position manager, hl_manage, run on
    this account);
  * the size cap (size_cap, tested on 1D): full size below 3 open the same
    way, then 3 / (open + 1) of the $ risk;
  * not filled in 24 hours -> cancelled; open 7 days -> closed at market;
  * the tracker closes it early (opposite signal) or ends it -> closed at
    market here too, so the HL book follows the published record.
One trade per coin. The picks come from the morning close set (_close_load).
`step` is pure: every read and write is injected, so it is tested without the
SDK, the network or a database.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

import size_cap

ENV = "testnet"
TAG = "1d"
MAINNET = "mainnet"
NETS = (ENV, MAINNET)
HOUR_MS = 3_600_000
FILL_MS = 24 * HOUR_MS
HOLD_MS = 7 * 24 * HOUR_MS
DEFAULT_RISK_USD = 30.0             # owner, Nov 28 2026: 3x (was 10)
DEFAULT_LEVERAGE = 5
DEFAULT_MAX_EXPOSURE_USD = 5000.0
WORKING = ("PENDING", "OPEN", "PARTIAL_TP")
KEEP = 300


def _flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


def _num_env(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return default


def _net(net: Optional[str]) -> str:
    return MAINNET if str(net or "").strip().lower() == MAINNET else ENV


def _var(name: str, net: Optional[str]) -> str:
    """The env-var name for this book: HL_1D_X -> HL_1D_MAINNET_X,
    HYPERLIQUID_1D_X -> HYPERLIQUID_1D_MAINNET_X on mainnet."""
    if _net(net) != MAINNET:
        return name
    for pre in ("HYPERLIQUID_1D_", "HL_1D_"):
        if name.startswith(pre):
            return pre + "MAINNET_" + name[len(pre):]
    return name


def tag(net: Optional[str] = None) -> str:
    return TAG if _net(net) == ENV else "1d-main"


def address(net: Optional[str] = None) -> str:
    return os.getenv(_var("HYPERLIQUID_1D_ACCOUNT_ADDRESS", net), "").strip()


def key(net: Optional[str] = None) -> str:
    return os.getenv(_var("HYPERLIQUID_1D_AGENT_KEY", net), "").strip()


def mode(net: Optional[str] = None) -> str:
    """"on", "test" (one trade, then only follow it) or "off"."""
    name = _var("HL_1D_EXECUTE", net)
    v = os.getenv(name, "").strip().lower()
    return "test" if v == "test" else "on" if _flag(name) else "off"


def gate(net: Optional[str] = None) -> Dict[str, Any]:
    """Whether the Vercel-configured book may act, and why not. No secret is revealed."""
    n = _net(net)
    return gate_for(n, mode(n), address(n), key(n),
                    names={"execute": f"{_var('HL_1D_EXECUTE', n)} is off",
                           "address": f"{_var('HYPERLIQUID_1D_ACCOUNT_ADDRESS', n)} is not set",
                           "key": f"{_var('HYPERLIQUID_1D_AGENT_KEY', n)} is not set"})


def gate_for(n: str, mode_: str, addr: str, key_: Optional[str], *, names: Dict[str, str]) -> Dict[str, Any]:
    """The gate for any book: its own mode / account / key plus the app-wide
    switches (HL_ALLOW_MAINNET on mainnet, LIVE_TRADING_ENABLED, the kill switch)."""
    why = []
    if mode_ == "off":
        why.append(names["execute"])
    if n == MAINNET and not _flag("HL_ALLOW_MAINNET"):
        why.append("HL_ALLOW_MAINNET is off")
    if not addr:
        why.append(names["address"])
    if not key_:
        why.append(names["key"])
    if _flag("HL_KILL_SWITCH"):
        why.append("HL_KILL_SWITCH is on")
    if not _flag("LIVE_TRADING_ENABLED"):
        why.append("LIVE_TRADING_ENABLED is off")
    # Never share an account with the main book ON THE SAME NETWORK. Testnet and
    # mainnet are separate ledgers, so one address on both is two accounts: the
    # main account (scalp / 4H) is on HYPERLIQUID_ENV (testnet unless set).
    main_net = MAINNET if os.getenv("HYPERLIQUID_ENV", "").strip().lower() == MAINNET else ENV
    if (addr and n in (ENV, main_net)
            and addr.lower() == os.getenv("HYPERLIQUID_ACCOUNT_ADDRESS", "").strip().lower()):
        why.append("the 1D account must not be the scalp's account")
    return {"ok": not why, "reasons": why, "env": n, "mode": mode_}


def cfg(net: Optional[str] = None) -> Dict[str, float]:
    n = _net(net)
    c = {"risk_usd": _num_env(_var("HL_1D_RISK_USD", n), DEFAULT_RISK_USD),
         "leverage": max(1, int(_num_env(_var("HL_1D_LEVERAGE", n), DEFAULT_LEVERAGE))),
         "max_exposure_usd": _num_env(_var("HL_1D_MAX_EXPOSURE_USD", n), DEFAULT_MAX_EXPOSURE_USD)}
    if n == MAINNET:
        c["daily_loss_usd"] = _num_env("HL_1D_MAINNET_DAILY_LOSS_USD", 3 * c["risk_usd"])
    return c


# ── Risk scaled with the balance (owner, Dec 16 2026) ───────────────────────
# OFF unless HL_1D_RISK_BASE_BALANCE_USD is set (mainnet: HL_1D_MAINNET_RISK_BASE_
# BALANCE_USD) = the total USDC at which the base risk (HL_1D_[MAINNET_]RISK_USD,
# e.g. $11) applies. Each pass: factor = total USDC now / base balance, never
# below 1 - so the risk follows the balance up AND back down, but never under
# the base; no ceiling (owner's choice). Whole balance (a deposit raises it too).
# The daily loss limit scales by the same factor. If the balance cannot be read,
# the base risk is used.
def risk_scale(conf: Dict[str, float], total_usd: Optional[float], net: Optional[str] = None):
    """(conf with the scaled risk, info). Pure apart from reading the base env."""
    n = _net(net)
    base = _num_env(_var("HL_1D_RISK_BASE_BALANCE_USD", n), 0.0)
    info: Dict[str, Any] = {"base_balance_usd": base or None, "total_usd": total_usd,
                            "base_risk_usd": conf.get("risk_usd")}
    if not base or base <= 0:
        return conf, {**info, "factor": 1.0, "on": False, "why": "no base balance set"}
    if total_usd is None:
        return conf, {**info, "factor": 1.0, "on": True, "why": "balance unreadable - base risk used"}
    factor = max(1.0, float(total_usd) / base)
    out = {**conf, "risk_usd": round(float(conf["risk_usd"]) * factor, 2)}
    if conf.get("daily_loss_usd") is not None:
        out["daily_loss_usd"] = round(float(conf["daily_loss_usd"]) * factor, 2)
    return out, {**info, "factor": round(factor, 4), "on": True, "risk_usd": out["risk_usd"],
                 "daily_loss_usd": out.get("daily_loss_usd")}


def loss_24h(book: Dict[str, Dict[str, Any]], now_ms: int) -> float:
    """$ lost by trades CLOSED in the last 24 hours (net of their wins; >= 0)."""
    pnl = sum(float(r["pnl_usd"]) for r in book.values() if r.get("pnl_usd") is not None
              and now_ms - int(r.get("closed_ms") or 0) <= 24 * HOUR_MS)
    return round(max(0.0, -pnl), 2)


# ── Drift alarm (owner, Dec 10 2026) ─────────────────────────────────────────
# The book watches its own live results. Once 30+ trades have closed since the
# owner last turned trading ON, it stops NEW trades when the last 30 average
# below -0.2R or the R drawdown since then passes 25R (well beyond the backtest's
# normal swings), and alerts once. Open trades keep their stops and targets.
# Turning trading ON again restarts the count from that moment.
DRIFT_N, DRIFT_MIN_AVG_R, DRIFT_MAX_DD_R = 30, -0.20, 25.0


def drift(book: Dict[str, Dict[str, Any]], since_ms: int = 0) -> Dict[str, Any]:
    """Live results since `since_ms`: {n, avg_last_r, dd_r, tripped, why}."""
    n_win = int(os.getenv("HL_1D_DRIFT_N", DRIFT_N) or DRIFT_N)
    min_avg = float(os.getenv("HL_1D_DRIFT_MIN_AVG_R", DRIFT_MIN_AVG_R) or DRIFT_MIN_AVG_R)
    max_dd = float(os.getenv("HL_1D_DRIFT_MAX_DD_R", DRIFT_MAX_DD_R) or DRIFT_MAX_DD_R)
    rows = sorted((r for r in book.values() if r.get("r_mult") is not None and r.get("closed_ms")
                   and int(r["closed_ms"]) >= int(since_ms or 0)), key=lambda r: int(r["closed_ms"]))
    rs = [float(r["r_mult"]) for r in rows]
    eq = peak = dd = 0.0
    for x in rs:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    last = rs[-n_win:]
    avg = round(sum(last) / len(last), 3) if last else None
    why = None
    if len(rs) >= n_win and avg is not None and avg < min_avg:
        why = f"the last {n_win} closed trades average {avg:+.2f}R (alarm below {min_avg:+.2f}R)"
    elif len(rs) >= n_win and dd > max_dd:
        why = f"the drawdown since trading was turned on is {dd:.1f}R (alarm above {max_dd:g}R)"
    return {"n": len(rs), "avg_last_r": avg, "dd_r": round(dd, 2), "tripped": why is not None, "why": why,
            "window": n_win}


def new_trades_block(book: Dict[str, Dict[str, Any]], now_ms: int, *, net: Optional[str] = None,
                     paused: bool = False, conf: Optional[Dict[str, float]] = None,
                     drift_since: Optional[int] = None) -> Optional[str]:
    """Why no NEW trade may open this pass (open ones are still followed), or None.
    `drift_since` (ms the owner last turned trading ON) switches the drift alarm on."""
    if paused:
        return "PAUSED"
    c = conf or cfg(net)
    lim = c.get("daily_loss_usd")
    if lim and loss_24h(book, now_ms) >= lim - 1e-9:
        return "DAILY_LOSS_STOP"
    if drift_since is not None and drift(book, drift_since)["tripped"]:
        return "DRIFT"
    return None


# ── Fast-drop exit (owner, Dec 10 2026; shock_exit_test ADV50) ──────────────
# HL_1D_SHOCK_EXIT = off (default) | half | full | half15. Before TP1, once per hour:
# when the last CLOSED 1H candle's close is >= 0.5R against the trade versus the
# close 4 hours earlier (R = entry -> original stop), close half (or all) at
# market, once per trade. Not a proven edge (it failed the "more money" bar):
# it trades a little profit for far fewer full stop-outs. The half's marker
# (io.mark_shock) keeps the break-even manager from mistaking it for TP1.
# half15 (owner, Dec 10 2026; shock_15m_test M15_4H): the same 0.5R-in-4h
# half-close, checked at every CLOSED 15m candle (16 bars back). It did not
# beat the hourly check on money (+0.005R, t < 2) but cut full losses by
# about a quarter more and lowered drawdown, at no average cost.
SHOCK_WINDOW_H, SHOCK_R = 4, 0.5
M15_MS = 15 * 60_000


# ── Re-entry gap (owner, Dec 14 2026; re_entry_test) ────────────────────────
# No new trade on a coin the SAME way within 48 hours of a filled trade on it
# that way closing. On 15m replays of the live book (no cooldown, one trade
# per coin) it passed in BOTH halves: avg R -0.034 -> -0.004 and +0.065 ->
# +0.098, total R up, drawdown down by about a third; the skipped trades
# averaged -0.12R / -0.07R. Unfilled orders do not count; the other way is free.
# HL_1D_REENTRY_GAP_H sets the hours; 0 / off turns it off.
REENTRY_GAP_H = 48.0


def reentry_gap_h() -> float:
    v = os.getenv("HL_1D_REENTRY_GAP_H", "").strip().lower()
    if v in ("off", "false", "no"):
        return 0.0
    try:
        return max(0.0, float(v)) if v else REENTRY_GAP_H
    except ValueError:
        return REENTRY_GAP_H


# BTC halving MID phase (6-18 months after a halving): 1D shorts lost or made
# nothing there in both cycles tested (2020 -0.29R, 2024 0.00R per trade), and a
# higher strength bar made it worse (halving_cycle_test, mid_short_floor_test,
# Dec 16 2026). Two cycles only, so OFF by default: HL_1D_MID_SHORT_SKIP=1
# (HL_1D_MAINNET_MID_SHORT_SKIP on mainnet) skips new 1D shorts in that phase.
# The 2028 date is an estimate; HL_1D_LAST_HALVING=YYYY-MM-DD sets the real one.
HALVINGS = ("2016-07-09", "2020-05-11", "2024-04-20", "2028-04-20")
MID_PHASE_MONTHS = (6.0, 18.0)


def _halving_dates() -> List[datetime]:
    out = []
    raw = list(HALVINGS)
    extra = os.getenv("HL_1D_LAST_HALVING", "").strip()
    if extra:
        raw.append(extra)
    for x in raw:
        try:
            out.append(datetime.strptime(x, "%Y-%m-%d").replace(tzinfo=timezone.utc))
        except ValueError:
            continue
    return sorted(out)


def halving_months(now_ms: int) -> Optional[float]:
    """Months since the last halving on or before now (None before the first)."""
    now = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc)
    past = [d for d in _halving_dates() if d <= now]
    if not past:
        return None
    return (now - past[-1]).days / 30.44


def halving_mid(now_ms: int) -> bool:
    m = halving_months(now_ms)
    return m is not None and MID_PHASE_MONTHS[0] <= m < MID_PHASE_MONTHS[1]


def mid_short_skip_on(net: Optional[str] = None) -> bool:
    return _flag(_var("HL_1D_MID_SHORT_SKIP", net))


# DOLLAR SHADOW CHECK (record only - changes no trade). dxy_filter_test (Dec 16
# 2026) found 1D shorts did worse while the US dollar was FALLING, in both eras
# (2018-21 -0.29R vs +0.04R; 2022-now +0.01R vs +0.11R, exactly at the bar).
# Pre-registered next step: tag each new 1D trade with the dollar's trend, the
# test's own definition, and compare live shorts once 30+ closed on falling days.
# FRED broad dollar index (DTWEXBGS): 20-observation change from values dated at
# least 7 days back (published weekly - no look-ahead); +-1% = RISING / FALLING.
DOLLAR_OBS, DOLLAR_LAG_DAYS, DOLLAR_PCT = 20, 7, 1.0
DOLLAR_SHADOW_MIN = 30


def dollar_trend(points: Iterable[Any], now_ms: int) -> Optional[str]:
    """points: [(YYYY-MM-DD, value), ...] -> "RISING" / "FLAT" / "FALLING" / None."""
    rows = []
    for d, v in points or []:
        try:
            ms = int(datetime.strptime(str(d)[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)
            rows.append((ms, float(v)))
        except (TypeError, ValueError):
            continue
    rows.sort()
    day = 24 * HOUR_MS
    cut = now_ms // day * day - DOLLAR_LAG_DAYS * day
    seen = [v for ms, v in rows if ms <= cut]
    if len(seen) <= DOLLAR_OBS or not seen[-1 - DOLLAR_OBS]:
        return None
    chg = (seen[-1] / seen[-1 - DOLLAR_OBS] - 1) * 100
    return "RISING" if chg >= DOLLAR_PCT else "FALLING" if chg <= -DOLLAR_PCT else "FLAT"


def dollar_shadow(book: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Closed, filled 1D SHORTS by the dollar's trend at placement (shadow check)."""
    rows = {}
    for tag in ("FALLING", "FLAT", "RISING"):
        rs = [float(r["r_mult"]) for r in book.values()
              if r.get("direction") == "SHORT" and r.get("filled_ms") and r.get("dollar") == tag
              and r.get("r_mult") is not None]
        rows[tag] = {"n": len(rs), "avg_r": round(sum(rs) / len(rs), 2) if rs else None,
                     "win_pct": round(100 * sum(1 for x in rs if x > 0) / len(rs), 1) if rs else None}
    rest = [float(r["r_mult"]) for r in book.values()
            if r.get("direction") == "SHORT" and r.get("filled_ms") and r.get("dollar") in ("FLAT", "RISING")
            and r.get("r_mult") is not None]
    f = rows["FALLING"]
    ready = f["n"] >= DOLLAR_SHADOW_MIN and len(rest) >= DOLLAR_SHADOW_MIN
    rest_avg = round(sum(rest) / len(rest), 2) if rest else None
    verdict = None
    if ready:
        verdict = "AGREES" if (rest_avg - f["avg_r"]) >= 0.10 else "DOES NOT AGREE"
    return {"shorts": rows, "rest_avg_r": rest_avg, "ready": ready, "verdict": verdict,
            "need": DOLLAR_SHADOW_MIN}


# STABLECOIN SHADOW CHECK (record only - changes no trade). stable_filter_test
# (Dec 16 2026): since 2022, 1D LONGS placed while total stablecoin supply was
# SHRINKING lost (-0.08R vs +0.14R per trade); 2018-21 could not test it (supply
# almost never shrank: 20 trades). Tag each new 1D trade with the supply trend,
# the test's own definition, and compare live longs once 30+ closed on shrinking
# days. DefiLlama total supply, 30-day change from the value dated the day
# before: >= +2% GROWING, < 0% SHRINKING, else STEADY.
STABLE_DAYS, STABLE_UP, STABLE_DOWN, STABLE_LAG_DAYS = 30, 2.0, 0.0, 1


def stable_trend(chart: Iterable[Any], now_ms: int) -> Optional[str]:
    """chart: DefiLlama stablecoincharts/all rows -> GROWING / STEADY / SHRINKING / None."""
    day = 24 * HOUR_MS
    sup = {}
    for r in chart or []:
        try:
            sup[int(r["date"]) * 1000 // day * day] = float((r.get("totalCirculatingUSD") or {}).get("peggedUSD"))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    d = now_ms // day * day - STABLE_LAG_DAYS * day
    now, past = sup.get(d), sup.get(d - STABLE_DAYS * day)
    if not now or not past:
        return None
    chg = (now / past - 1) * 100
    return "GROWING" if chg >= STABLE_UP else "SHRINKING" if chg < STABLE_DOWN else "STEADY"


def _shadow(book: Dict[str, Dict[str, Any]], key: str, direction: str, bad: str,
            tags: Iterable[str]) -> Dict[str, Any]:
    def rs(pred):
        return [float(r["r_mult"]) for r in book.values()
                if r.get("direction") == direction and r.get("filled_ms") and r.get("r_mult") is not None
                and pred(r.get(key))]
    rows = {}
    for t in tags:
        x = rs(lambda v, t=t: v == t)
        rows[t] = {"n": len(x), "avg_r": round(sum(x) / len(x), 2) if x else None,
                   "win_pct": round(100 * sum(1 for y in x if y > 0) / len(x), 1) if x else None}
    rest = rs(lambda v: v is not None and v != bad)
    f = rows[bad]
    ready = f["n"] >= DOLLAR_SHADOW_MIN and len(rest) >= DOLLAR_SHADOW_MIN
    rest_avg = round(sum(rest) / len(rest), 2) if rest else None
    verdict = ("AGREES" if (rest_avg - f["avg_r"]) >= 0.10 else "DOES NOT AGREE") if ready else None
    return {"rows": rows, "bad": bad, "rest_avg_r": rest_avg, "ready": ready, "verdict": verdict,
            "need": DOLLAR_SHADOW_MIN}


def stable_shadow(book: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Closed, filled 1D LONGS by the stablecoin supply trend at placement."""
    out = _shadow(book, "stable", "LONG", "SHRINKING", ("SHRINKING", "STEADY", "GROWING"))
    out["longs"] = out.pop("rows")
    return out


# VOLATILITY SHADOW CHECK (record only - changes no trade). atr_ratio_1d_test
# (Dec 18 2026): skipping / half-sizing volatility EXPANSIONS failed both eras,
# but picks in a COMPRESSION (the coin's ATR(14) < 0.7x its 100-day average)
# did best in both (+0.13R / +0.17R vs ~+0.03R) - found after the run, so it
# must prove itself on new trades. Tag each new 1D trade with the band of its
# pick candle (the last CLOSED daily candle, the test's own definition) and
# compare live once enough closed compression trades exist.
VOL_ATR_N, VOL_AVG_DAYS, VOL_LO, VOL_HI, VOL_SHADOW_MIN = 14, 100, 0.7, 1.8, 60


def vol_band(daily: Sequence[Dict[str, Any]], now_ms: int) -> Optional[str]:
    """COMPRESSION / NORMAL / EXPANSION for the last daily candle closed before
    now_ms (the forming candle is dropped), or None without enough history."""
    day = 24 * HOUR_MS
    c = [r for r in daily or [] if int(r.get("timestamp") or 0) < now_ms // day * day]
    n, m = VOL_ATR_N, VOL_AVG_DAYS
    if len(c) < n + m + 1:
        return None
    try:
        trs = [max(float(c[k]["high"]) - float(c[k]["low"]),
                   abs(float(c[k]["high"]) - float(c[k - 1]["close"])),
                   abs(float(c[k]["low"]) - float(c[k - 1]["close"]))) for k in range(1, len(c))]
    except (KeyError, TypeError, ValueError):
        return None
    atrs = [sum(trs[k - n + 1:k + 1]) / n for k in range(n - 1, len(trs))]
    if len(atrs) < m + 1:
        return None
    avg = sum(atrs[-m - 1:-1]) / m
    if avg <= 0:
        return None
    r = atrs[-1] / avg
    return "COMPRESSION" if r < VOL_LO else "EXPANSION" if r > VOL_HI else "NORMAL"


def vol_shadow(book: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Closed, filled 1D trades (both sides) by the volatility band at placement.
    AGREES when compression trades beat the rest by 0.10R+ per trade."""
    def rs(pred):
        return [float(r["r_mult"]) for r in book.values()
                if r.get("filled_ms") and r.get("r_mult") is not None and pred(r.get("vol"))]
    rows = {}
    for t in ("COMPRESSION", "NORMAL", "EXPANSION"):
        x = rs(lambda v, t=t: v == t)
        rows[t] = {"n": len(x), "avg_r": round(sum(x) / len(x), 2) if x else None,
                   "win_pct": round(100 * sum(1 for y in x if y > 0) / len(x), 1) if x else None}
    rest = rs(lambda v: v in ("NORMAL", "EXPANSION"))
    comp = rows["COMPRESSION"]
    ready = comp["n"] >= VOL_SHADOW_MIN and len(rest) >= VOL_SHADOW_MIN
    rest_avg = round(sum(rest) / len(rest), 2) if rest else None
    verdict = ("AGREES" if (comp["avg_r"] - rest_avg) >= 0.10 else "DOES NOT AGREE") if ready else None
    return {"bands": rows, "rest_avg_r": rest_avg, "ready": ready, "verdict": verdict, "need": VOL_SHADOW_MIN}


def closed_recently(book: Dict[str, Dict[str, Any]], coin: str, direction: str, ref_ms: int,
                    gap_h: Optional[float] = None) -> bool:
    """A FILLED trade on `coin` the same way closed less than the gap before
    `ref_ms` - or after it. The step passes the pick's DAILY CLOSE as `ref_ms`,
    as re_entry_test decided it: once, at the close, so a pick blocked then
    stays skipped all day instead of slipping in when the 48 h run out (KAS,
    Dec 16 2026: published 8 AM, placed 11:34 when the window ended)."""
    gap = reentry_gap_h() if gap_h is None else gap_h
    if gap <= 0:
        return False
    return any(_ckey(r.get("coin")) == _ckey(coin) and r.get("direction") == direction and r.get("filled_ms")
               and r.get("state") == "closed" and r.get("closed_ms")
               and ref_ms - int(r["closed_ms"]) < gap * HOUR_MS for r in book.values())


DAY_CLOSE_MS = 86_400_000


def day_close(now_ms: int) -> int:
    """The daily close (00:00 UTC = 8 AM SGT) today's picks were published at."""
    return int(now_ms) // DAY_CLOSE_MS * DAY_CLOSE_MS


def shock_mode() -> str:
    m = os.getenv("HL_1D_SHOCK_EXIT", "off").strip().lower()
    return m if m in ("half", "full", "half15") else "off"


def shock_move(r: Dict[str, Any], closes: List[Dict[str, Any]],
               bar_ms: int = HOUR_MS) -> Optional[float]:
    """The move in R (in the trade's favour > 0) from the close SHOCK_WINDOW_H hours
    before the last closed candle to it, using only candles after the fill.
    `closes` = [{"t": open_ms, "c": close}] oldest first (1H, or 15m with
    bar_ms=M15_MS). None if too few."""
    filled = int(r.get("filled_ms") or 0)
    back = SHOCK_WINDOW_H * HOUR_MS // bar_ms
    rows = [c for c in closes if int(c["t"]) >= filled // bar_ms * bar_ms]
    if len(rows) < back + 1:
        return None
    entry, sl = float(r["entry"]), float(r["sl"])
    risk = abs(entry - sl)
    if risk <= 0:
        return None
    sgn = 1 if r["direction"] == "LONG" else -1
    return sgn * (float(rows[-1]["c"]) - float(rows[-1 - back]["c"])) / risk


def _shock_check(r: Dict[str, Any], io: Any, positions: Dict[str, Any], now_ms: int,
                 out: Dict[str, Any], mode: Optional[str] = None) -> Optional[str]:
    """Runs the fast-drop exit for one open trade; "closed" when it closed all.
    `mode`: the auto-tuned setting when one applies (auto_tune), else the env."""
    mode = mode if mode in ("off", "half", "full", "half15") else shock_mode()
    if mode == "off" or r.get("shock_ms"):
        return None
    bar_ms = M15_MS if mode == "half15" else HOUR_MS
    slot = now_ms // bar_ms
    key = "shock_slot15" if mode == "half15" else "shock_hour"
    if r.get(key) == slot:
        return None                                      # once per closed candle, as tested
    candles = getattr(io, "candles_15m" if mode == "half15" else "candles_1h", None)
    if candles is None:
        return None
    r[key] = slot
    coin = r["coin"]
    live = _live_size(r, positions)
    if r.get("size") and live < float(r["size"]) * 0.97:
        return None                                      # TP1 already took a part: the rule is before TP1
    bars = candles(coin, now_ms)
    mv = shock_move(r, bars, bar_ms)
    if mv is None or mv > -SHOCK_R:
        return None
    sz = live if mode == "full" else io.round_sz(live / 2, int(r.get("sz_decimals") or 0))
    if not sz:
        return None
    ok, detail = io.accepted(io.reduce(coin, sz, io.cloid(r["signal_id"], "shock")))
    if not ok:
        out["errors"].append({"coin": coin, "step": "fast-drop exit", "error": str(detail)[:120]})
        return None
    r.update(shock_ms=now_ms, shock_move_r=round(mv, 2), shock_mode=mode)
    mark = getattr(io, "mark_shock", None)
    if mark is not None:
        mark(coin, now_ms)
    out.setdefault("shocked", []).append(f"{coin} {mode} ({mv:+.2f}R in {SHOCK_WINDOW_H}h)")
    try:
        last = bars[-1] if bars else {}
        px = float(last["c"] if "c" in last else last["close"]) if last else None
    except (KeyError, TypeError, ValueError, IndexError):
        px = None
    out.setdefault("shock_notes", []).append(
        {"what": out["shocked"][-1], "symbol": r.get("symbol") or coin, "direction": r.get("direction"),
         "entry": r.get("fill_px") or r.get("entry"), "px": px, "at": now_ms, "filled_ms": r.get("filled_ms")})
    if mode == "full":
        entry_gone = cancel_entry_rest(r, io, out)
        if not _call(io, "confirm_flat", False, coin):
            out["errors"].append({"coin": coin, "step": "fast-drop exit",
                                  "error": "the full close left part of the position open - stop kept"})
            return None
        if not entry_gone:
            return "cleanup_pending"                     # keep the record and protection
        io.cancel_exits(coin)
        r.update(state="closed", closed_ms=now_ms,
                 reason=f"closed on a fast drop ({mv:+.2f}R in {SHOCK_WINDOW_H}h, before TP1)")
        out["closed"].append(r)
        return "closed"
    return None


# ── Liquidity check (owner, Dec 10 2026) ─────────────────────────────────────
MAX_SPREAD_PCT, MIN_DEPTH_USD, DEPTH_BAND = 0.5, 10_000.0, 0.01


def book_liquidity(levels: Any) -> Optional[Dict[str, float]]:
    """{spread_pct, depth_usd} from a Hyperliquid l2Book `levels` [[bids], [asks]]:
    depth = $ resting within 1% of the mid on both sides. None if unreadable."""
    try:
        bids = [(float(x["px"]), float(x["sz"])) for x in levels[0]]
        asks = [(float(x["px"]), float(x["sz"])) for x in levels[1]]
    except (TypeError, KeyError, ValueError, IndexError):
        return None
    if not bids or not asks:
        return None
    mid = (bids[0][0] + asks[0][0]) / 2
    if mid <= 0:
        return None
    depth = sum(px * sz for px, sz in bids + asks if abs(px - mid) <= DEPTH_BAND * mid)
    return {"spread_pct": round((asks[0][0] - bids[0][0]) / mid * 100, 4), "depth_usd": round(depth, 2)}


def too_thin(liq: Optional[Dict[str, float]]) -> bool:
    if not liq:
        return False                                     # unreadable: never blocks on its own
    return liq["spread_pct"] > MAX_SPREAD_PCT or liq["depth_usd"] < MIN_DEPTH_USD


def _f(x) -> Optional[float]:
    try:
        v = float(x)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def pick_levels(p: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """{entry, sl, tps} of a close pick when they are coherent, else None."""
    e, sl = _f(p.get("entry")), _f(p.get("sl"))
    tps = [t for t in (_f(x) for x in p.get("tp_targets") or []) if t]
    d = str(p.get("direction") or "").upper()
    if not e or not sl or not tps or d not in ("LONG", "SHORT"):
        return None
    sgn = 1 if d == "LONG" else -1
    if sgn * (e - sl) <= 0 or any(sgn * (t - e) <= 0 for t in tps):
        return None
    return {"entry": e, "sl": sl, "tps": sorted(tps, key=lambda t: sgn * t), "direction": d}


K_SCALE = 1000.0


def scaled_coin(io: Any, sym: str, table: Dict[str, Any]):
    """(Hyperliquid coin, price scale). A coin Hyperliquid lists only per 1,000
    (kSHIB, kPEPE, kBONK...) trades at 1,000x our price; ONLY this book converts,
    so every other path keeps treating the symbol as not listed."""
    coin = io.resolve(sym, table)
    if coin is not None:
        return coin, 1.0
    k = f"k{str(sym).upper()}"
    return (k, K_SCALE) if k in (table or {}) else (None, 1.0)


def size_for(levels: Dict[str, Any], risk_usd: float, factor: float) -> Dict[str, float]:
    """Notional that loses risk_usd x factor at the stop."""
    stop_pct = abs(levels["entry"] - levels["sl"]) / levels["entry"]
    return {"notional_usd": round(risk_usd * factor / stop_pct, 2), "stop_pct": stop_pct}


def _detail(io: Any, sid: str) -> Optional[Dict[str, Any]]:
    fn = getattr(io, "detail", None)
    try:
        return fn(sid) if fn else None
    except Exception:                                    # noqa: BLE001
        return None


EARLY_EXIT = {"OPPOSITE_SIGNAL_8H": "8H", "OPPOSITE_SIGNAL": "1D"}


def ended_text(st: str, row: Optional[Dict[str, Any]], *, filled: bool) -> str:
    """Why the book let a trade go because the PUBLISHED pick ended - in words,
    with the tracker's own close reason (e.g. the tested 8H early exit). A
    stop at the entry price is the break-even stop (moved to entry after
    TP1), not a loss; say so instead of a bare "tracker sl_hit"."""
    st = str(st or "").upper()
    row = row or {}
    entry, close = _f(row.get("entry_price")), _f(row.get("close_price"))
    px = f" ({_px(close)})" if close else ""
    why = str(row.get("close_reason") or "").upper()
    sym = str(row.get("symbol") or "").upper().replace("USDT", "") or "the coin"
    d = str(row.get("direction") or "").upper()
    opp = {"LONG": "SHORT", "SHORT": "LONG"}.get(d, "the other way")
    if st == "SL_HIT":
        hits = sum(1 for t in row.get("targets") or [] if t.get("hit_at"))
        if entry and close and abs(close / entry - 1) <= 0.002:
            what = (f"ended at break-even - stopped at its entry{px} after TP{hits}, the stop having moved there"
                    if hits else f"was stopped at its entry price{px}")
        else:
            what = f"hit its stop{px}"
    elif st == "TP_HIT":
        what = f"reached its final target{px}"
    elif st == "CLOSED" and why in EARLY_EXIT:
        tf = EARLY_EXIT[why]
        what = (f"was closed early at the {tf} close{px}: {sym}'s {tf} signal turned {opp} at 62+ "
                f"(the tested early exit)")
    elif st == "EXPIRED":
        what = f"reached its time limit{px}"
    elif st in ("CLOSED", "CANCELLED"):
        what = f"was {st.lower()}{px}" + (f" ({why.lower().replace('_', ' ')})"
                                          if why and why != st else "")
    else:
        what = f"ended ({st.lower() or 'unknown'})"
    return (f"the published pick {what} - ours was closed at market to match" if filled
            else f"the published pick {what} before our order filled - cancelled to match")


def _done(io: Any, cloid: str) -> bool:
    try:
        o = io.order(cloid)
    except Exception:                                    # noqa: BLE001
        return False
    return bool(o) and str(o.get("status") or "").lower() in ("filled", "triggered")


def hl_exit_text(r: Dict[str, Any], io: Any) -> str:
    """How a trade ended ON Hyperliquid (the position is gone): which of our
    own orders filled - the final target, the stop, or the break-even stop
    after TP1. Read from the exchange's order records by client order id."""
    sid = r.get("signal_id") or ""
    tps = r.get("tps") or []
    try:
        tp_hit = [i for i in range(1, len(tps)) if _done(io, io.cloid(sid, f"tp{i}"))]
        if _done(io, io.cloid(sid, "tp3")):
            got = f" after TP{' and TP'.join(map(str, tp_hit))}" if tp_hit else ""
            return f"final target hit on Hyperliquid ({_px(tps[-1] if tps else None)}){got} - fully closed"
        if _done(io, io.cloid(sid, "sl")):
            return f"stop hit on Hyperliquid ({_px(r.get('sl'))}) - a full loss of the risk"
        if tp_hit:
            return (f"break-even stop hit on Hyperliquid at the entry ({_px(r.get('entry'))}) after "
                    f"TP{' and TP'.join(map(str, tp_hit))} - the rest closed at no loss")
    except Exception:                                    # noqa: BLE001
        pass
    return "closed on Hyperliquid by its stop or a target (which one could not be read)"


def _active(rec: Dict[str, Any]) -> bool:
    return rec.get("state") in ("pending", "open")


def test_cap(book: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """"test" mode = ONE real trade, then only follow it. The trade is used up
    once a pick is waiting / open or has FILLED; a pick cancelled before it
    ever filled (e.g. KAS: the tracker ended it first) did not test anything,
    so the next pick may take its place. {"cap": 0 | 1, "used_by": coin}."""
    for r in sorted(book.values(), key=lambda x: -int(x.get("placed_ms") or 0)):
        if _active(r) or r.get("filled_ms"):
            return {"cap": 0, "used_by": r.get("coin")}
    return {"cap": 1, "used_by": None}


# ── Execution safety guard (P0, Dec 15 2026) ─────────────────────────────────
# OFF unless HL_1D_SAFETY_GUARD is on. When on, a pass:
#  * does nothing at all when the exchange account read is not verified (a
#    null / partial clearinghouseState is not a flat account: without this the
#    pass would mark every open trade closed and cancel its stop);
#  * re-reads the account before treating a missing position as closed;
#  * takes the entry claim fail-CLOSED (no local-file fallback: on a new
#    serverless instance that file is empty, so a KV error allowed a re-send);
#  * never releases the claim when the entry's outcome is UNKNOWN (timeout,
#    unreadable reply): it records the entry and reconciles it by client id;
#  * runs the pre-entry gate (hl_reconcile.entry_gate): no NEW entries while the
#    account state, margin or prices are unknown, or a position is larger than
#    the book recorded. Existing trades are always still managed.
def safety_guard_on() -> bool:
    return _flag("HL_1D_SAFETY_GUARD")


def _ckey(coin: Any) -> str:
    """Positions are keyed upper-case; records keep Hyperliquid's own name
    (kSHIB). Every lookup goes through this so the two always match."""
    return str(coin or "").upper()


def step(book: Dict[str, Dict[str, Any]], picks: List[Dict[str, Any]], *, io: Any,
         now_ms: int, conf: Optional[Dict[str, float]] = None, max_new: Optional[int] = None) -> Dict[str, Any]:
    """One pass. `book` {signal_id: record} is updated in place. `io` supplies:
      positions() -> [{coin, side, size, entry_px}]     table() -> asset table
      mid(coin) -> float|None                           status(signal_id) -> tracker status|None
      order(cloid) -> hl_account.order_status dict|None
      place(coin, is_buy, size, px, sl, tp, cloids, leverage) -> entry_status dict
      tp(coin, is_buy_exit, size, px, cloid) -> resp    cancel(coin, oid)
      close(coin, cloid) -> resp                        cancel_exits(coin)
      free_usd() -> float|None                          resolve(symbol, table) -> coin|None
      round_px(px, sz_dec), round_sz(sz, sz_dec), accepted(resp) -> (ok, detail)
      cloid(signal_id, intent) -> str
    Returns {"placed": [...], "filled": [...], "closed": [...], "skipped": {...}, "errors": [...]}."""
    conf = conf or cfg()
    out: Dict[str, Any] = {"placed": [], "filled": [], "closed": [], "skipped": {}, "errors": []}
    guard = safety_guard_on()
    # Replay protection is mandatory on mainnet even if the wider guard is off.
    mainnet = getattr(io, "network", None) == "mainnet"
    protect_entry = mainnet or guard
    mid_short_skip = mid_short_skip_on("mainnet" if mainnet else None)
    if guard and not _call(io, "state_ok", True):
        out["blocked_by"] = "STATE_UNKNOWN"
        out["errors"].append({"step": "account read", "error": "account state not verified - pass skipped, "
                                                               "nothing changed"})
        return out
    positions = {_ckey(p.get("coin")): p for p in io.positions()}
    table = io.table()

    # 1) the trades already in the book
    for sid, r in book.items():
        if not _active(r):
            continue
        coin = r["coin"]
        st = io.status(sid)
        if r["state"] == "pending":
            o = io.order(r["cloid"])
            if protect_entry and r.get("outcome_unknown") and _resolve_unknown(r, o, now_ms, out):
                continue
            if o and o.get("status") == "filled" or _ckey(coin) in positions:
                r.update(state="open", filled_ms=now_ms)
                _add_tps(r, io, table, out, _live_size(r, positions))
                out["filled"].append(r)
            elif now_ms - r["placed_ms"] >= FILL_MS or (st and st not in WORKING):
                try:
                    if not cancel_entry_rest(r, io, out):
                        continue
                    if not _call(io, "confirm_flat", False, coin):
                        out["errors"].append({"coin": coin, "step": "cancel", "error":
                                              "position not confirmed flat after entry cleanup - kept pending"})
                        continue
                    r.update(state="cancelled", closed_ms=now_ms,
                             reason="our limit order did not fill within 24 hours - cancelled" if now_ms - r["placed_ms"] >= FILL_MS
                             else ended_text(st, _detail(io, sid), filled=False))
                    out["closed"].append(r)
                except Exception as exc:                 # noqa: BLE001
                    out["errors"].append({"coin": coin, "step": "cancel", "error": type(exc).__name__})
            continue
        # open
        if _ckey(coin) not in positions:                 # the stop or the last target filled
            if guard and not _call(io, "confirm_flat", True, coin):
                out["errors"].append({"coin": coin, "step": "close check",
                                      "error": "position missing from one read but not confirmed flat - kept open"})
                continue
            if not cancel_entry_rest(r, io, out):
                continue
            # A remaining entry could have filled between the first position
            # read and its cancellation. Only retire after a FRESH flat read.
            if not _call(io, "confirm_flat", False, coin):
                out["errors"].append({"coin": coin, "step": "close check",
                                      "error": "position not confirmed flat after entry cleanup - kept open"})
                continue
            r.update(state="closed", closed_ms=now_ms, reason=hl_exit_text(r, io))
            io.cancel_exits(coin)
            out["closed"].append(r)
            continue
        entry_gone = None
        if r.get("entry_cleanup_pending"):
            # A previous close left the exact entry unresolved. Retry only
            # that cleanup; keep normal management of any remaining exposure.
            entry_gone = cancel_entry_rest(r, io, out)
        try:
            if r.get("size"):
                _repair_tps(r, io, table, out, _live_size(r, positions), now_ms)
        except Exception as exc:                         # noqa: BLE001 - never blocks the exits below
            out["errors"].append({"coin": coin, "step": "tp repair", "error": type(exc).__name__})
        try:
            if _shock_check(r, io, positions, now_ms, out, conf.get("shock_mode")) in ("closed", "cleanup_pending"):
                continue
        except Exception as exc:                         # noqa: BLE001 - never blocks the exits below
            out["errors"].append({"coin": coin, "step": "fast-drop exit", "error": type(exc).__name__})
        try:
            _tp1_watch(r, io, positions, now_ms, out)
        except Exception as exc:                         # noqa: BLE001 - never blocks the exits below
            out["errors"].append({"coin": coin, "step": "tp1 watch", "error": type(exc).__name__})
        why = None
        hold_ms = int(conf.get("hold_ms") or HOLD_MS)
        if now_ms - (r.get("filled_ms") or r["placed_ms"]) >= hold_ms:
            why = f"held {hold_ms // (24 * HOUR_MS)} days (the time limit) - closed at market"
        elif st and st not in WORKING:
            why = ended_text(st, _detail(io, sid), filled=True)
        if why:
            try:
                if entry_gone is None:
                    entry_gone = cancel_entry_rest(r, io, out)
                # Still perform the existing risk-reducing close even if
                # cancellation is unresolved, but never retire its record.
                ok, detail = io.accepted(io.close(coin, io.cloid(sid, close_intent(r))))
                if ok and not _call(io, "confirm_flat", False, coin):
                    # A market close is immediate-or-cancel: on a thin book it can fill only
                    # PART. Keep the stop and targets (reduce-only, they cover what is left)
                    # and the record open; the next pass closes the rest with a new id.
                    r["close_tries"] = int(r.get("close_tries") or 0) + 1
                    out["errors"].append({"coin": coin, "step": "close",
                                          "error": "market close left part of the position open - "
                                                   "stop kept, retried next pass"})
                elif ok and not entry_gone:
                    # A fresh fill may appear later; an accepted close has
                    # used this client id even if the entry remains unknown.
                    r["close_tries"] = int(r.get("close_tries") or 0) + 1
                elif ok:
                    io.cancel_exits(coin)
                    r.update(state="closed", closed_ms=now_ms, reason=why)
                    out["closed"].append(r)
                else:
                    out["errors"].append({"coin": coin, "step": "close", "error": str(detail)[:120]})
            except Exception as exc:                     # noqa: BLE001
                out["errors"].append({"coin": coin, "step": "close", "error": type(exc).__name__})

    # 2) new picks, strongest first, sized by what is already open the same way
    if mainnet:
        # Validate before sorting. Bad cache data cannot interrupt management
        # above, consume a replay claim or prevent a valid sibling from running.
        import rec_policy
        eligible = []
        for pick in picks:
            if not isinstance(pick, dict):
                continue
            score = pick.get("strength")
            if rec_policy.valid_strength(score) and rec_policy.meets_min_strength(score):
                eligible.append(pick)
            elif str(pick.get("signal_id") or "") not in book:
                symbol = str(pick.get("symbol") or "").upper()
                if symbol:
                    out["skipped"][symbol] = "INVALID_STRENGTH"
        picks = eligible
    busy = {_ckey(r["coin"]) for r in book.values() if _active(r)} | set(positions)
    if guard:
        import hl_reconcile as _rc
        try:
            free = io.free_usd()
        except Exception:                                # noqa: BLE001
            free = None
        gate = _rc.entry_gate(book, True, positions, free, now_ms=now_ms)
        out["gate"] = gate
        if gate["result"] in ("BLOCK", "UNKNOWN"):
            for p in picks:
                sym = str(p.get("symbol") or "").upper()
                if sym and str(p.get("signal_id") or "") not in book:
                    out["skipped"][sym] = f"SAFETY_GATE_{gate['result']}"
            return out
    exposure = sum(float(r.get("notional_usd") or 0) for r in book.values() if _active(r))
    for p in sorted(picks, key=lambda x: -float(x.get("strength") or 0)):
        if max_new is not None and len(out["placed"]) >= max_new:
            break
        sid = str(p.get("signal_id") or "")
        sym = str(p.get("symbol") or "").upper()
        if not sid or sid in book:
            continue
        lv = pick_levels(p)
        if not lv:
            out["skipped"][sym] = "BAD_LEVELS"
            continue
        if lv["direction"] == "SHORT" and mid_short_skip and halving_mid(now_ms):
            out["skipped"][sym] = "HALVING_MID_SHORT"         # off unless HL_1D_MID_SHORT_SKIP
            continue
        st = io.status(sid)
        if st is not None and st not in ("PENDING", "OPEN"):
            out["skipped"][sym] = f"TRACKER_{st}"
            continue
        coin, scale = scaled_coin(io, sym, table)
        if coin is None:
            out["skipped"][sym] = "NOT_ON_HYPERLIQUID"
            continue
        if scale != 1.0:                                 # kSHIB etc.: prices per 1,000 coins
            lv = {**lv, "entry": lv["entry"] * scale, "sl": lv["sl"] * scale,
                  "tps": [t * scale for t in lv["tps"]]}
        if _ckey(coin) in busy:
            out["skipped"][sym] = "COIN_BUSY"
            continue
        if closed_recently(book, coin, lv["direction"], day_close(now_ms), conf.get("reentry_gap_h")):
            out["skipped"][sym] = "RECENTLY_CLOSED"           # same coin, same way, closed < 48h ago
            continue
        mid = io.mid(coin)
        sgn = 1 if lv["direction"] == "LONG" else -1
        if not mid or sgn * (mid - lv["sl"]) <= 0 or sgn * (mid - lv["tps"][0]) >= 0:
            out["skipped"][sym] = "PRICE_MOVED_ON"            # already through the stop or TP1
            continue
        liq_fn = getattr(io, "liquidity", None)
        if liq_fn is not None:
            try:
                liq = liq_fn(coin)
            except Exception:                            # noqa: BLE001 - a failed read never blocks
                liq = None
            if too_thin(liq):
                out["skipped"][sym] = "THIN_BOOK"
                continue
        same = {r["coin"] for r in book.values() if _active(r) and r["direction"] == lv["direction"]}
        factor = size_cap.factor(len(same))
        sz = size_for(lv, conf["risk_usd"], factor)
        if exposure + sz["notional_usd"] > conf["max_exposure_usd"] + 1e-9:
            out["skipped"][sym] = "MAX_EXPOSURE"
            continue
        info = table.get(coin) or {}
        dec = int(info.get("sz_decimals") or 0)
        lev = max(1, min(int(conf["leverage"]), int(info.get("max_leverage") or conf["leverage"])))
        free = io.free_usd()
        if free is not None and sz["notional_usd"] / lev > free:
            out["skipped"][sym] = "INSUFFICIENT_MARGIN"
            continue
        size = io.round_sz(sz["notional_usd"] / lv["entry"], dec)
        if not size or size * lv["entry"] < 10:
            out["skipped"][sym] = "BELOW_MIN_NOTIONAL"
            continue
        px, sl, last = (io.round_px(v, dec) for v in (lv["entry"], lv["sl"], lv["tps"][-1]))
        cl = {k: io.cloid(sid, k) for k in ("open", "sl", "tp3")}
        claim = getattr(io, "claim", None)
        if mainnet:
            # A lost book AND a missing KV key must not replay a resting or
            # historical order. Only an explicit unknownOid permits a new send.
            claim = getattr(io, "claim_strict", None)
            if not callable(claim):
                out["skipped"][sym] = "CLAIM_UNAVAILABLE"
                continue
            try:
                prior = io.order(cl["open"])
            except Exception:
                prior = None
            if not isinstance(prior, dict) or type(prior.get("known")) is not bool:
                out["skipped"][sym] = "ENTRY_LOOKUP_UNKNOWN"
                continue
            # Only a resting entry can be recovered from a missing book here.
            # A past fill could already be closed. Never recreate its exits.
            if prior["known"] and not (
                prior.get("status") == "open" and prior.get("oid")
                and prior.get("coin") == coin and prior.get("orig_sz") == size
                and prior.get("side") == ("B" if lv["direction"] == "LONG" else "A")
            ):
                out["skipped"][sym] = "ALREADY_PLACED"
                continue
        elif guard and getattr(io, "claim_strict", None) is not None:
            claim = io.claim_strict
        release = getattr(io, "release", lambda _s: None)
        res = None
        try:
            claimed = True if claim is None else claim(sid)
        except Exception as exc:                         # noqa: BLE001 - fail closed: never send unclaimed
            out["skipped"][sym] = "CLAIM_UNAVAILABLE"
            out["errors"].append({"coin": coin, "step": "claim", "error": type(exc).__name__})
            continue
        if not claimed or (mainnet and prior["known"]):
            # Claimed already. If Hyperliquid HAS this entry but the book does not
            # (the save after placing failed), take it into the book so it is
            # managed; otherwise another run is placing it - skip.
            o = prior if mainnet else io.order(cl["open"])
            if o and o.get("known") and o.get("status") in ("open", "filled"):
                res = {"state": "filled" if o.get("status") == "filled" else "resting", "oid": o.get("oid")}
                out.setdefault("adopted", []).append(coin)
            else:
                out["skipped"][sym] = "ALREADY_PLACED"
                continue
        if res is None:
            try:
                res = io.place(coin, lv["direction"] == "LONG", size, px, sl, last, cl, lev)
            except Exception as exc:                     # noqa: BLE001
                out["errors"].append({"coin": coin, "step": "place", "error": type(exc).__name__})
                if not protect_entry:
                    release(sid)
                    continue
                res = {"state": "unknown", "error": type(exc).__name__}
            if mainnet and not isinstance(res, dict):
                res = {"state": "unknown"}
            if res.get("state") == "error" and (not protect_entry or res.get("explicit")):
                out["errors"].append({"coin": coin, "step": "place", "error": str(res.get("error"))[:120]})
                release(sid)                             # the exchange said no: safe to try again
                continue
            if protect_entry and res.get("state") not in ("resting", "filled"):
                # sent, outcome unknown: keep the claim, record it, reconcile by client id
                out.setdefault("unknown", []).append(coin)
                res = {"state": "unknown", "oid": None}
        r = {"signal_id": sid, "symbol": sym, "coin": coin, "direction": lv["direction"],
             "entry": px, "sl": sl, "tps": [io.round_px(t, dec) for t in lv["tps"]], "size": size,
             "sz_decimals": dec, "notional_usd": round(size * px, 2), "leverage": lev, "size_cap": factor,
             "risk_usd": round(conf["risk_usd"] * factor, 2), "cloid": cl["open"], "oid": res.get("oid"),
             "placed_ms": now_ms, "state": "pending", "strength": p.get("strength"),
             **({"dollar": conf["dollar_trend"]} if conf.get("dollar_trend") else {}),
             **({"stable": conf["stable_trend"]} if conf.get("stable_trend") else {}),
             **({"vol": (conf.get("vol_bands") or {})[sym]} if (conf.get("vol_bands") or {}).get(sym) else {}),
             **({"outcome_unknown": True} if res.get("state") == "unknown" else {}),
             **({"px_scale": scale} if scale != 1.0 else {})}
        book[sid] = r
        busy.add(_ckey(coin))
        exposure += r["notional_usd"]
        out["placed"].append(r)
        if res.get("state") == "filled":
            r.update(state="open", filled_ms=now_ms, fill_px=res.get("avg_px"))
            _add_tps(r, io, table, out)
            out["filled"].append(r)
    return out


def _call(io: Any, name: str, default: Any, *a: Any) -> Any:
    fn = getattr(io, name, None)
    return default if fn is None else fn(*a)


# Explicitly terminal orderStatus values (limit entries, not triggers).
# Unknown or malformed statuses do not prove that a resting entry is gone.
_ENTRY_TERMINAL = {
    "filled", "canceled", "cancelled", "rejected", "margincanceled",
    "vaultwithdrawalcanceled", "openinterestcapcanceled", "selftradecanceled",
    "reduceonlycanceled", "siblingfilledcanceled", "delistedcanceled",
    "liquidatedcanceled", "scheduledcancel", "tickrejected",
    "mintradentlrejected", "perpmarginrejected",
    "reduceonlyrejected", "badalopxrejected", "ioccancelrejected",
    "badtriggerpxrejected", "marketordernoliquidityrejected",
    "positionincreaseatopeninterestcaprejected", "positionflipatopeninterestcaprejected",
    "tooaggressiveatopeninterestcaprejected", "openinterestincreaserejected",
    "insufficientspotbalancerejected", "oraclerejected", "perpmaxpositionrejected",
}


def cancel_entry_rest(r: Dict[str, Any], io: Any, out: Optional[Dict[str, Any]] = None) -> bool:
    """True only when a fresh exact-order lookup proves the original entry
    terminal. A cancel call can return a rejection inside HTTP 200, or race
    with a fill. Do not retire the book record on acknowledgment alone."""
    coin, cloid, oid = r.get("coin"), r.get("cloid"), r.get("oid")

    def unresolved(detail):
        r["entry_cleanup_pending"] = True
        r.pop("entry_rest_cancelled", None)             # old optimistic flag is not evidence
        if out is not None:
            out["errors"].append({"coin": coin, "step": "cancel entry rest", "error": detail})
        return False

    def read(ref):
        try:
            return io.order(ref) if ref is not None and ref != "" else None
        except Exception:                              # noqa: BLE001
            return None

    def identity_ok(o, expected_oid):
        return (isinstance(o, dict) and o.get("known") is True
                and bool(coin) and _ckey(o.get("coin")) == _ckey(coin)
                and o.get("oid") is not None
                and (expected_oid is None or str(o["oid"]) == str(expected_oid)))

    def terminal(o):
        return str(o.get("status") or "").lower() in _ENTRY_TERMINAL

    def resolved(o):
        r.pop("entry_cleanup_pending", None)
        r["oid"] = o["oid"]                            # retain an ID found through the client id
        if str(o.get("status") or "").lower() in ("canceled", "cancelled"):
            r["entry_rest_cancelled"] = True
        else:
            r.pop("entry_rest_cancelled", None)
        return True

    if not coin or (not cloid and oid is None):
        return unresolved("entry order identity unavailable - kept active")
    o = read(cloid)
    if isinstance(o, dict) and o.get("known") is True:
        if not identity_ok(o, oid):
            return unresolved("entry order identity mismatch - kept active")
        oid = o["oid"]                                 # exact client-ID lookup supplies the oid
        r["oid"] = oid                                # preserve it even if cancellation is unresolved
    elif oid is not None:
        o = read(oid)
        if isinstance(o, dict) and o.get("known") is True and not identity_ok(o, oid):
            return unresolved("entry order identity mismatch - kept active")
    if identity_ok(o, oid) and terminal(o):
        return resolved(o)
    if oid is None:
        return unresolved("entry order id unavailable - kept active")
    try:
        io.cancel(coin, oid)
    except Exception:                                  # noqa: BLE001
        pass                                           # a timed-out cancel may have succeeded
    # Re-read the exact oid, including when the cancel returned an error.
    # Only a verified terminal state is proof; never trust a cached flag.
    final = read(oid)
    if identity_ok(final, oid) and terminal(final):
        return resolved(final)
    return unresolved("entry cancellation not confirmed by exchange - kept active")


def close_intent(r: Dict[str, Any]) -> str:
    """The client-id intent for a market close: a retry after a PARTIAL close
    needs a new id (the exchange rejects a re-used one as a duplicate)."""
    n = int(r.get("close_tries") or 0)
    return "close" if not n else f"close{n}"


UNKNOWN_GRACE_MS = 10 * 60_000


def _resolve_unknown(r: Dict[str, Any], o: Optional[Dict[str, Any]], now_ms: int, out: Dict[str, Any]) -> bool:
    """An entry sent with an unknown outcome, looked up by its client id.
    True when this pass settled it here (the caller moves on)."""
    if o is None:
        return True                                      # lookup failed: wait, never re-send
    if not o.get("known"):
        if now_ms - int(r.get("placed_ms") or 0) >= UNKNOWN_GRACE_MS:
            r.update(state="cancelled", closed_ms=now_ms, outcome_unknown=False,
                     reason="the entry never reached the exchange (no order with its client id) - not re-sent")
            out["closed"].append(r)
        return True
    r["outcome_unknown"] = False
    if o.get("oid") is not None:
        r["oid"] = o["oid"]
    if o.get("status") in ("canceled", "cancelled", "rejected", "marginCanceled"):
        r.update(state="cancelled", closed_ms=now_ms, reason=f"the exchange {o.get('status')} the entry")
        out["closed"].append(r)
        return True
    return False                                         # open / filled: the normal pending path


MIN_ORDER_USD = 10.5          # Hyperliquid rejects orders under $10 (valued at THEIR price)


def tp_plan(size: float, tps: List[float], dec: int, round_sz) -> List[tuple]:
    """[(i, px, size)] for the resting TP limits. Thirds when each third is worth
    >= MIN_ORDER_USD at its own price; else halves (half at TP1, TP3 - attached at
    the entry - closes the rest); else none (TP3 only). A small position (e.g. $5
    risk) cannot be split into thirds: a short's lower targets value each third
    under Hyperliquid's $10 minimum, which rejected LINK's TP1 / TP2 (Dec 7 2026)."""
    n = len(tps)
    for parts in range(n, 1, -1):
        chunk = round_sz(size / parts, dec)
        legs = list(enumerate(tps[:parts - 1], start=1))
        if chunk and all(chunk * px >= MIN_ORDER_USD for _, px in legs):
            return [(i, px, chunk) for i, px in legs]
    return []


def _add_tps(r: Dict[str, Any], io: Any, table: Dict[str, Any], out: Dict[str, Any],
             size: Optional[float] = None) -> None:
    """TP1 (and TP2) as reduce-only limits, split by tp_plan on the position
    actually held (TP3, attached at the entry, closes what is left)."""
    tps = r.get("tps") or []
    if len(tps) < 2:
        r["tps_ok"] = True
        return
    plan = tp_plan(size or r["size"], tps, int(r.get("sz_decimals") or 0), io.round_sz)
    r["tp_split"] = len(plan) + 1
    exit_buy = r["direction"] != "LONG"
    ok_all = True
    for i, px, sz in plan:
        try:
            ok, detail = io.accepted(io.tp(r["coin"], exit_buy, sz, px, io.cloid(r["signal_id"], f"tp{i}")))
            if not ok:
                ok_all = False
                out["errors"].append({"coin": r["coin"], "step": f"tp{i}", "error": str(detail)[:120]})
                _note_err(r, f"tp{i}", detail)
        except Exception as exc:                         # noqa: BLE001
            ok_all = False
            out["errors"].append({"coin": r["coin"], "step": f"tp{i}", "error": type(exc).__name__})
            _note_err(r, f"tp{i}", type(exc).__name__)
    r["tps_ok"] = ok_all


# ── TP1 watch for a trade with no TP1 order (owner, Dec 15 2026) ────────────
# A small position cannot rest a TP1 order (Hyperliquid's $10 minimum: ICP,
# Dec 15, held only its final target), so nothing ever took TP1 and the stop
# never moved to entry - not the tested rule. For such a trade the pass watches
# TP1 itself: once the price reaches it, half is closed at market when that half
# is worth >= the minimum (the break-even manager then moves the stop to entry,
# as after any TP1 fill); otherwise a stop at the entry is placed for the whole
# position (the manager cancels the old one). Once per trade; 3 tries.
TP1W_TRIES = 3


def _tp1_order_outcome(resp, *, stop, requested):
    """Classify one order response without confusing acknowledgement with execution."""
    if not isinstance(resp, dict) or resp.get("status") != "ok":
        return "unknown", None
    envelope = resp.get("response")
    if not isinstance(envelope, dict) or envelope.get("type") != "order":
        return "unknown", None
    data = envelope.get("data")
    statuses = data.get("statuses") if isinstance(data, dict) else None
    if not isinstance(statuses, list) or len(statuses) != 1 or not isinstance(statuses[0], dict):
        return "unknown", None
    status = statuses[0]
    if set(status) == {"error"} and isinstance(status["error"], str) and status["error"].strip():
        return "rejected", status["error"]
    if stop and set(status) == {"resting"} and isinstance(status["resting"], dict):
        oid = status["resting"].get("oid")
        if type(oid) is int and oid > 0:
            return "stop_placed", oid
    filled = status.get("filled")
    if set(status) == {"filled"} and isinstance(filled, dict):
        try:
            size = Decimal(str(filled.get("totalSz")))
            want = Decimal(str(requested))
            if size.is_finite() and want.is_finite() and 0 < size <= want:
                return ("filled" if size == want else "partial"), size
        except (InvalidOperation, ValueError):
            pass
    return "unknown", None


def _tp1_watch(r: Dict[str, Any], io: Any, positions: Dict[str, Any], now_ms: int,
               out: Dict[str, Any]) -> None:
    tps = r.get("tps") or []
    tries = int(r.get("tp1w_tries") or 0)
    if (r.get("tp_split") != 1 or len(tps) < 2 or r.get("tp1w_ms")
            or r.get("tp1w_state") == "unknown" or tries >= TP1W_TRIES):
        return
    coin = r["coin"]

    def error(detail):
        out["errors"].append({"coin": coin, "step": "tp1 watch", "error": str(detail)[:120]})

    def unknown(detail, cloid=None):
        r.update(tp1w_state="unknown", tp1w_cloid=cloid)
        error(f"{detail}; reconcile before retry")

    if tries and r.get("tp1w_state") != "rejected":
        unknown("Prior attempt has no confirmed outcome")
        return
    p = positions.get(str(coin).upper()) or {}
    live = _live_size(r, positions)
    mid = io.mid(coin)
    if not live or not mid:
        return
    sgn = 1 if r["direction"] == "LONG" else -1
    if sgn * (float(mid) - float(tps[0])) < 0:
        return                                           # TP1 not reached yet
    dec = int(r.get("sz_decimals") or 0)
    half = io.round_sz(live / 2, dec)
    stop = not (half and half * float(mid) >= MIN_ORDER_USD)
    requested = live if stop else half
    if stop:
        try:
            be = float(p.get("entry_px") or r.get("fill_px") or r["entry"])
        except (TypeError, ValueError):
            be = float(r.get("fill_px") or r["entry"])
        px = io.round_px(be, dec)

    attempt = tries + 1
    intent = f"tp1w:{attempt}"
    cloid = io.cloid(r["signal_id"], intent)
    # Persist the claim before the exchange call. If saving the book fails
    # afterwards, this same attempt cannot place a second order on the next pass.
    try:
        fresh = io.claim_tp1_watch(r["signal_id"], intent)
    except Exception as exc:
        error(f"Attempt not sent: claim unavailable ({type(exc).__name__})")
        return
    if not fresh:
        unknown("Previous attempt outcome unknown", cloid)
        return
    r.update(tp1w_tries=attempt, tp1w_cloid=cloid, tp1w_requested_sz=requested)
    try:
        resp = (io.be_stop(coin, r["direction"] != "LONG", requested, px, cloid) if stop
                else io.reduce(coin, requested, cloid))
        outcome, detail = _tp1_order_outcome(resp, stop=stop, requested=requested)
    except Exception as exc:                             # noqa: BLE001
        unknown(f"Exchange outcome unknown ({type(exc).__name__})", cloid)
        return
    if outcome == "unknown":
        unknown("Exchange outcome unknown", cloid)
        return
    r["tp1w_state"] = outcome
    if outcome == "rejected":
        error(detail)
        return
    r.update(tp1w_ms=now_ms, tp1w="stop" if stop else ("partial" if outcome == "partial" else "half"))
    if outcome == "stop_placed":
        r["tp1w_stop_oid"] = detail
        what = f"exchange confirmed a new stop at entry ({_px(px)}); removal of the previous stop is not confirmed"
    else:
        r["tp1w_filled_sz"] = str(detail)
        order = "entry stop" if stop else "market reduction"
        what = (f"{order} filled {detail:f} of {requested:g} {coin}"
                + ("; no automatic top-up" if outcome == "partial" else "")
                + ("; any separate stop move is not confirmed here" if not stop else ""))
    out.setdefault("tp1_watch", []).append(
        f"{r.get('symbol') or coin} {r['direction']} reached TP1 ~{_px(mid)} (no TP1 order): {what}.")


LIVE_ORDER = ("open", "filled", "triggered")
RETRY_MAX, RETRY_GAP_MS = 3, 30 * 60_000


def _live_size(r: Dict[str, Any], positions: Optional[Dict[str, Any]]) -> float:
    """The position Hyperliquid actually holds (a limit entry can fill only in
    part); the book's planned size when unknown."""
    p = (positions or {}).get(str(r.get("coin") or "").upper()) or {}
    try:
        live = abs(float(p.get("size") or p.get("szi") or 0))
    except (TypeError, ValueError):
        live = 0.0
    planned = float(r.get("size") or 0)
    if not planned:
        return live
    return min(planned, live) if live > 0 else planned


def _note_err(r: Dict[str, Any], step: str, err: str, now_ms: Optional[int] = None) -> None:
    errs = list(r.get("tp_errors") or [])[-2:]
    errs.append({"step": step, "error": str(err)[:120], "ms": now_ms})
    r["tp_errors"] = errs


def _repair_tps(r: Dict[str, Any], io: Any, table: Dict[str, Any], out: Dict[str, Any],
                size: Optional[float] = None, now_ms: Optional[int] = None) -> None:
    """Each resting target the trade should have (tp_plan on the position
    actually held) that Hyperliquid never accepted - unknown, or kept as
    REJECTED / cancelled (e.g. under the $10 minimum, or sized for a fuller
    entry than filled) - is placed again under a fresh order id ("tp<i>b",
    "tp<i>c", "tp<i>d"): up to RETRY_MAX tries per target, RETRY_GAP_MS apart.
    An order that is open, filled or triggered is left alone; a failed lookup
    waits for the next pass. Each failure is kept on the record (tp_errors).
    The break-even move goes by the position's fills, not by order ids."""
    if (r.get("tps_ok") and "tp_tries" in r) or len(r.get("tps") or []) < 2:
        return                                          # (no "tp_tries" yet: checked by this rule once)
    now = int(now_ms or 0)
    if r.get("tp_retry_ms") and now - int(r["tp_retry_ms"]) < RETRY_GAP_MS:
        return
    plan = tp_plan(size or r["size"], r["tps"], int(r.get("sz_decimals") or 0), io.round_sz)
    exit_buy = r["direction"] != "LONG"
    tries = {str(k): int(v) for k, v in (r.get("tp_tries") or {}).items()}
    suffix = "bcd"
    done, sent = True, False
    for i, px, sz in plan:
        st = []
        for intent in [f"tp{i}"] + [f"tp{i}{c}" for c in suffix]:
            o = io.order(io.cloid(r["signal_id"], intent))
            if o is None:
                return                                  # lookup failed: next pass
            st.append(o.get("status") if o.get("known") else None)
        if any(x in LIVE_ORDER for x in st):
            continue
        n = tries.get(str(i), 0)
        if n >= RETRY_MAX:
            continue                                    # gave up on this one: it stays in tp_errors
        done = False
        tries[str(i)] = n + 1
        sent = True
        try:
            ok, detail = io.accepted(io.tp(r["coin"], exit_buy, sz, px,
                                           io.cloid(r["signal_id"], f"tp{i}{suffix[n]}")))
            if ok:
                out.setdefault("repaired", []).append(f"{r['coin']} TP{i}")
            else:
                out["errors"].append({"coin": r["coin"], "step": f"tp{i} retry", "error": str(detail)[:120]})
                _note_err(r, f"tp{i} retry {n + 1}", detail, now_ms)
        except Exception as exc:                        # noqa: BLE001
            out["errors"].append({"coin": r["coin"], "step": f"tp{i} retry", "error": type(exc).__name__})
            _note_err(r, f"tp{i} retry {n + 1}", type(exc).__name__, now_ms)
    r["tp_tries"] = tries
    r["tp_retry"] = sorted(int(k) for k in tries)
    r["tp_split"] = len(plan) + 1
    if sent:
        r["tp_retry_ms"] = now
    r["tps_ok"] = done


def _px(v) -> str:
    return f"{v:,.6g}" if v else "-"


_SGT = timezone(timedelta(hours=8))


def _when(ms) -> str:
    """'12 Dec 6:25 PM' in SGT, or '' without a time."""
    try:
        return datetime.fromtimestamp(int(ms) / 1000, _SGT).strftime("%d %b %-I:%M %p") if ms else ""
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _held(a, b) -> str:
    mins = max(0, (int(b) - int(a)) // 60_000)
    d, h, m = mins // 1440, mins % 1440 // 60, mins % 60
    return f"{d}d {h}h" if d else (f"{h}h {m}m" if h else f"{m}m")


def _times(kind: str, r: Dict[str, Any]) -> str:
    """The note's time line (SGT): placed / filled at, or opened → closed and how long held."""
    placed, filled, closed = r.get("placed_ms"), r.get("filled_ms"), r.get("closed_ms")
    if kind == "placed":
        return f"🕒 placed {_when(placed)} SGT" if _when(placed) else ""
    if kind == "filled":
        return f"🕒 filled {_when(filled)} SGT" if _when(filled) else ""
    if filled and _when(filled) and _when(closed):
        return f"🕒 opened {_when(filled)} → closed {_when(closed)} SGT (held {_held(filled, closed)})"
    if _when(closed):
        return f"🕒 ended {_when(closed)} SGT" + (f" (placed {_when(placed)})" if _when(placed) else "")
    return ""


def shock_note(n: Dict[str, Any], net: Optional[str] = None) -> str:
    """The fast-drop alert: what, at what price vs the entry, and when (SGT)."""
    what = n.get("what") or ""
    act = ("closed HALF at market; the rest keeps its stop and targets" if "half" in what.split(" (")[0]
           else "closed at market")
    line = f"⚡ 1D {_net(net)} · {what}: fast drop against the trade before TP1 - {act}"
    px = f"~{_px(n['px'])}" if n.get("px") else ""
    entry = f"entry {_px(n['entry'])}" if n.get("entry") else ""
    if px or entry:
        line += "\n" + " · ".join(x for x in (f"{n.get('symbol', '')} {n.get('direction') or ''}".strip(),
                                             f"closed {px}" if px else "", entry) if x)
    when = _when(n.get("at"))
    if when:
        line += f"\n🕒 {when} SGT" + (f" (opened {_when(n['filled_ms'])}, held {_held(n['filled_ms'], n['at'])})"
                                     if n.get("filled_ms") and _when(n["filled_ms"]) else "")
    return line


# ── Why a pick waited (owner, Dec 16 2026: KAS placed 11:34, 3.5 h after the close,
# and the skip reason was already overwritten) ─────────────────────────────────
# waits = {symbol: {"first_ms", "reasons": [{"reason", "from_ms"}]}}, one per UTC day.
def track_waits(waits: Dict[str, Any], skipped: Dict[str, str], placed: Iterable[str],
                now_ms: int):
    """(waits, changed): a new entry when a pick is first skipped, a new reason
    only when it CHANGES (so the store is written rarely); placed picks drop out."""
    waits = dict(waits or {})
    changed = False
    for sym in placed:
        if sym in waits:
            waits.pop(sym)
            changed = True
    for sym, why in (skipped or {}).items():
        w = waits.get(sym)
        if w is None:
            waits[sym] = {"first_ms": now_ms, "reasons": [{"reason": why, "from_ms": now_ms}]}
            changed = True
        elif w["reasons"][-1]["reason"] != why:
            w["reasons"].append({"reason": why, "from_ms": now_ms})
            changed = True
    return waits, changed


def _hm(ms: int) -> str:
    m = max(0, int(ms // 60_000))
    return f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{m}m"


def wait_text(w: Optional[Dict[str, Any]], now_ms: int) -> Optional[str]:
    """'⏳ waited 3h 28m: THIN_BOOK 8:06 AM → 11:33 AM SGT' for a pick placed after skips."""
    if not w or not w.get("reasons"):
        return None
    rs = w["reasons"]
    parts = []
    for i, x in enumerate(rs):
        end = rs[i + 1]["from_ms"] if i + 1 < len(rs) else now_ms
        parts.append(f"{x['reason']} {_when(x['from_ms'])} → {_when(end)}")
    return f"⏳ waited {_hm(now_ms - int(w['first_ms']))}: " + " · ".join(parts) + " SGT"


def note(kind: str, r: Dict[str, Any], net: Optional[str] = None) -> str:
    msg, t = _note(kind, r, net), _times(kind, r)
    if kind == "placed" and r.get("waited"):
        t = (t + "\n" if t else "") + r["waited"]
    if not t:
        return msg
    cut = msg.find("\n1D traded record")                # the time sits above the record line
    return msg + f"\n{t}" if cut < 0 else msg[:cut] + f"\n{t}" + msg[cut:]


def _note(kind: str, r: Dict[str, Any], net: Optional[str] = None) -> str:
    head = (f"📘 1D on HL testnet · {r['symbol']} {r['direction']}" if _net(net) == ENV
            else f"💰 1D on HL MAINNET (real money) · {r['symbol']} {r['direction']}")
    if kind == "placed":
        cap = f" · size {r['size_cap']:g}× (size cap)" if r.get("size_cap", 1) < 1 else ""
        return (f"{head}\nlimit {_px(r['entry'])} · stop {_px(r['sl'])} · targets "
                f"{' / '.join(_px(t) for t in r['tps'])}\n${r['notional_usd']:,.0f} at {r['leverage']}x = "
                f"${r['risk_usd']:g} at the stop{cap} · cancelled if not filled in 24h")
    if kind == "filled":
        return f"{head}: filled ~{_px(r.get('fill_px') or r['entry'])} · " + {3: "TP1/TP2 placed, a third each", 2: "TP1 placed for half (thirds would be under Hyperliquid's $10 minimum)", 1: "only the final target (too small to split)"}.get(r.get("tp_split") or 3, "targets placed")
    if r.get("pnl_usd") is not None:
        rr = f" ({r['r_mult']:+.2f}R)" if r.get("r_mult") is not None else ""
        rec = record_line(r.get("_record"))
        return (f"{head}: closed ({r.get('reason')}) · P&L ${r['pnl_usd']:+,.2f}{rr}"
                + (f"\n{rec}" if rec else ""))
    return f"{head}: {r.get('state')} ({r.get('reason')})"


# ── the record of what was actually TRADED (owner, Nov 30 2026) ─────────────
# Only picks whose order FILLED count (e.g. one day only ICP filled of five);
# unfilled / cancelled picks are not trades. P&L is Hyperliquid's own: the
# closed round trip rebuilt from the account's fills (hl_account.closed_trades),
# fees included.

def attach_pnl(book: Dict[str, Dict[str, Any]], trades: List[Dict[str, Any]]) -> int:
    """Fill pnl_usd / exit_px / r_mult on closed records that have none yet,
    from closed round trips on the same coin and side that closed after the
    fill. In place; returns how many got one."""
    used, n = set(), 0
    for r in sorted(book.values(), key=lambda x: x.get("filled_ms") or 0):
        if r.get("state") != "closed" or r.get("pnl_usd") is not None or not r.get("filled_ms"):
            continue
        side = "long" if r.get("direction") == "LONG" else "short"
        cands = [t for t in trades if str(t.get("coin") or "").upper() == r["coin"] and t.get("side") == side
                 and int(t.get("closed_at") or 0) >= int(r["filled_ms"]) - 60_000 and id(t) not in used]
        if not cands:
            continue
        t = min(cands, key=lambda x: int(x.get("closed_at") or 0))
        used.add(id(t))
        r["pnl_usd"] = round(float(t.get("pnl_usd") or 0), 2)
        r["exit_px"] = t.get("exit_px")
        r["r_mult"] = round(r["pnl_usd"] / float(r["risk_usd"]), 2) if r.get("risk_usd") else None
        n += 1
    return n


def oversized(r: Dict[str, Any]) -> bool:
    """A trade the book had to CUT back to its recorded size (duplicate entries
    made the position far bigger than planned - testnet GRAM, Dec 12 2026: 174
    planned, 1,240 closed). Its P&L measures the excess size, not the strategy,
    so the record and the stats leave it out (and say how many they left out)."""
    return bool(r.get("reduced_to_record"))


def record(book: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Only the picks that were actually traded (filled); oversized trades are
    counted apart (`oversized_excluded`), not in the results."""
    traded = [r for r in book.values() if r.get("filled_ms")]
    done = [r for r in traded if r.get("pnl_usd") is not None and not oversized(r)]
    pnl = [float(r["pnl_usd"]) for r in done]
    rs = [float(r["r_mult"]) for r in done if r.get("r_mult") is not None]
    return {"traded": len(traded), "open": sum(1 for r in traded if r.get("state") == "open"),
            "closed": len(done), "wins": sum(1 for x in pnl if x > 0),
            "win_pct": round(100 * sum(1 for x in pnl if x > 0) / len(pnl), 1) if pnl else None,
            "pnl_usd": round(sum(pnl), 2), "avg_r": round(sum(rs) / len(rs), 2) if rs else None,
            "not_filled": sum(1 for r in book.values() if r.get("state") == "cancelled" and not r.get("filled_ms")),
            "oversized_excluded": sum(1 for r in traded if r.get("pnl_usd") is not None and oversized(r))}


def record_line(rec: Optional[Dict[str, Any]]) -> str:
    if not rec or not rec.get("closed"):
        return ""
    return (f"1D traded record: {rec['closed']} closed · win {rec['win_pct']}% · ${rec['pnl_usd']:+,.2f}"
            + (f" · avg {rec['avg_r']:+.2f}R" if rec.get("avg_r") is not None else "")
            + f" · {rec['open']} open · {rec['not_filled']} picks never filled (not counted)"
            + (f" · {rec['oversized_excluded']} oversized trade{'s' if rec['oversized_excluded'] != 1 else ''}"
               " left out (cut back to size)" if rec.get("oversized_excluded") else ""))


def stats(book: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """The dashboard's numbers from the TRADED, closed trades: profit factor,
    average win / loss, best / worst, the equity curve (cumulative P&L by close
    time) and a per-coin table."""
    done = sorted((r for r in book.values() if r.get("filled_ms") and r.get("pnl_usd") is not None
                   and not oversized(r)),
                  key=lambda r: int(r.get("closed_ms") or r.get("filled_ms") or 0))
    pnl = [float(r["pnl_usd"]) for r in done]
    wins, losses = [x for x in pnl if x > 0], [x for x in pnl if x <= 0]
    gw, gl = sum(wins), -sum(losses)
    curve, run = [], 0.0
    for r, x in zip(done, pnl):
        run += x
        curve.append({"t": int(r.get("closed_ms") or r.get("filled_ms") or 0), "pnl": round(run, 2)})
    peak, dd = 0.0, 0.0
    for c in curve:
        peak = max(peak, c["pnl"])
        dd = max(dd, peak - c["pnl"])
    coins: Dict[str, Dict[str, Any]] = {}
    for r, x in zip(done, pnl):
        c = coins.setdefault(r["coin"], {"coin": r["coin"], "trades": 0, "wins": 0, "pnl_usd": 0.0})
        c["trades"] += 1
        c["wins"] += x > 0
        c["pnl_usd"] = round(c["pnl_usd"] + x, 2)
    return {"closed": len(done),
            "oversized_excluded": sum(1 for r in book.values() if r.get("filled_ms")
                                      and r.get("pnl_usd") is not None and oversized(r)),
            "profit_factor": round(gw / gl, 2) if gl > 0 else None,
            "avg_win_usd": round(gw / len(wins), 2) if wins else None,
            "avg_loss_usd": round(-gl / len(losses), 2) if losses else None,
            "best_usd": round(max(pnl), 2) if pnl else None, "worst_usd": round(min(pnl), 2) if pnl else None,
            "max_drawdown_usd": round(dd, 2), "curve": curve,
            "by_coin": sorted(coins.values(), key=lambda c: c["pnl_usd"])}


def summary(book: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    rows = list(book.values())
    return {"pending": sum(r.get("state") == "pending" for r in rows),
            "open": sum(r.get("state") == "open" for r in rows),
            "closed": sum(r.get("state") == "closed" for r in rows),
            "cancelled": sum(r.get("state") == "cancelled" for r in rows),
            "exposure_usd": round(sum(float(r.get("notional_usd") or 0) for r in rows if _active(r)), 2)}


def trim(book: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Keep every active record and the latest finished ones."""
    act = {k: v for k, v in book.items() if _active(v)}
    done = sorted(((k, v) for k, v in book.items() if not _active(v)),
                  key=lambda kv: kv[1].get("closed_ms") or kv[1].get("placed_ms") or 0)[-KEEP:]
    return {**dict(done), **act}


def real_io(*, status_fn: Callable[[str], Optional[str]], net: Optional[str] = None):
    """The SDK / info-API wiring for `step`. Must run inside
    hl_account.using(address(net), key(net), tag(net))."""
    ENV = _net(net)                                      # noqa: N806 - this book's network
    pre = "1d" if ENV == "testnet" else "1dm"
    import hl_account as ha
    import hl_exchange as he
    import hl_execution as hx
    import hl_meta as hm

    class IO:
        network = ENV

        def __init__(self):
            addr = ha.account_address()
            if addr:
                raw = ha._post_info({"type": "clearinghouseState", "user": addr}, env=ENV)
                import hl_reconcile as _rc
                self._state_ok = _rc.state_valid(raw)
                self._state = ha.parse_state(raw, addr, ENV)
            else:
                self._state_ok = False
                self._state = ha.account_state(env=ENV)
            self._orders = None
            self._mids = None
            self._placed_margin = 0.0

        def positions(self):
            return self._state.get("open_positions") or []

        def state_ok(self):
            return self._state_ok

        def confirm_flat(self, coin):
            """A second, verified read: True only if it parses AND has no position on `coin`."""
            try:
                import hl_reconcile as _rc
                raw = ha._post_info({"type": "clearinghouseState", "user": ha.account_address()}, env=ENV)
                return _rc.state_valid(raw) and _ckey(coin) not in {_ckey(k) for k in _rc.positions_of(raw)}
            except Exception:                            # noqa: BLE001
                return False

        def table(self):
            return hm.asset_table(env=ENV)

        def free_usd(self):
            """Money not tied up yet - on a unified account the spot USDC
            minus its hold; with separate balances perps free + spot."""
            a = self._state.get("account_value_usd")
            try:
                sd = ha.spot_usdc_detail(env=ENV)
            except Exception:                            # noqa: BLE001
                sd = {"total": None, "hold": 0.0}
            if a is None and sd["total"] is None:
                return None
            return ha.balance_view(a, self._state.get("withdrawable_usd"), sd["total"], sd["hold"],
                                   perps_used=self._state.get("total_margin_used_usd"),
                                   reserved=self._reserved())["free_usd"]

        def total_usd(self):
            """Total USDC (perps value + spot not on hold on a unified account), or None."""
            a = self._state.get("account_value_usd")
            try:
                sd = ha.spot_usdc_detail(env=ENV)
            except Exception:                            # noqa: BLE001
                return None
            if a is None and sd["total"] is None:
                return None
            return ha.balance_view(a, self._state.get("withdrawable_usd"), sd["total"], sd["hold"],
                                   perps_used=self._state.get("total_margin_used_usd"))["total_usd"]

        def _reserved(self):
            """Margin our resting ENTRY orders hold (notional / leverage), plus what
            this pass placed since the account was read. A failed read counts as
            the whole perps value reserved, so free money is never over-counted."""
            lev = max(1.0, float(cfg(ENV).get("leverage") or DEFAULT_LEVERAGE))
            try:
                od = ha._post_info({"type": "frontendOpenOrders", "user": ha.account_address()}, env=ENV) or []
                held = sum(float(o.get("sz") or 0) * float(o.get("limitPx") or 0) for o in od
                           if isinstance(o, dict) and not o.get("reduceOnly") and not o.get("isTrigger"))
            except Exception:                            # noqa: BLE001
                return float(self._state.get("account_value_usd") or 0)
            return held / lev + self._placed_margin

        def mid(self, coin):
            if self._mids is None:
                self._mids = ha.all_mids(env=ENV) or {}
            return _f(self._mids.get(coin))

        def status(self, sid):
            return status_fn(sid)

        def detail(self, sid):
            fn = getattr(status_fn, "detail", None)
            return fn(sid) if fn else None

        def order(self, cloid):
            return ha.order_status(cloid, env=ENV)

        def candles_1h(self, coin, now_ms):
            """CLOSED 1H candles of the last ~10 hours, oldest first: [{"t", "c"}]."""
            rows = ha._post_info({"type": "candleSnapshot", "req": {
                "coin": coin, "interval": "1h", "startTime": now_ms - 10 * HOUR_MS, "endTime": now_ms}}, env=ENV) or []
            out = [{"t": int(x["t"]), "c": float(x["c"])} for x in rows
                   if isinstance(x, dict) and int(x.get("t") or 0) + HOUR_MS <= now_ms]
            return sorted(out, key=lambda x: x["t"])

        def candles_15m(self, coin, now_ms):
            """CLOSED 15m candles of the last ~6 hours, oldest first: [{"t", "c"}]."""
            rows = ha._post_info({"type": "candleSnapshot", "req": {
                "coin": coin, "interval": "15m", "startTime": now_ms - 6 * HOUR_MS, "endTime": now_ms}}, env=ENV) or []
            out = [{"t": int(x["t"]), "c": float(x["c"])} for x in rows
                   if isinstance(x, dict) and int(x.get("t") or 0) + M15_MS <= now_ms]
            return sorted(out, key=lambda x: x["t"])

        def reduce(self, coin, size, cloid):
            return he.send_market_reduce(coin, size, cloid, ENV)

        def be_stop(self, coin, exit_buy, size, px, cloid):
            return he.send_stop(coin, exit_buy, size, px, cloid=cloid, env=ENV)

        def mark_shock(self, coin, ms):
            """Tell the break-even manager this coin's reduction was a fast-drop
            exit, not TP1 (hl_manage.shock_marks)."""
            try:
                import kv as _kv
                k = f"hl:shock:{ENV}:{ha.account_address().lower()}"
                d = json.loads(_kv.get_value(k) or "{}")
                d[str(coin)] = int(ms)
                _kv.set_value(k, json.dumps(d), ttl_seconds=14 * 86_400)
            except Exception:                            # noqa: BLE001
                pass

        def liquidity(self, coin):
            data = ha._post_info({"type": "l2Book", "coin": coin}, env=ENV) or {}
            return book_liquidity(data.get("levels"))

        def place(self, coin, is_buy, size, px, sl, tp, cl, lev):
            self._placed_margin += float(size) * float(px) / max(1.0, float(lev or 1))
            return he.entry_status(he.send_limit_open_with_tpsl(
                coin, is_buy, size, px, sl, tp, cloid=cl["open"], sl_cloid=cl["sl"], tp_cloid=cl["tp3"],
                env=ENV, leverage=lev))

        def tp(self, coin, exit_buy, size, px, cloid):
            return he.send_take_profit(coin, exit_buy, size, px, cloid=cloid, env=ENV)

        def cancel(self, coin, oid):
            return he.cancel_order(coin, oid, ENV)

        def close(self, coin, cloid):
            return he.send_market_close(coin, cloid, ENV)

        def cancel_exits(self, coin):
            if self._orders is None:
                self._orders = ha._post_info({"type": "frontendOpenOrders", "user": ha.account_address()},
                                             env=ENV) or []
            for o in self._orders:
                if _ckey(o.get("coin")) == _ckey(coin) and o.get("reduceOnly"):
                    try:
                        he.cancel_order(coin, o.get("oid"), ENV)
                    except Exception:                    # noqa: BLE001
                        pass

        resolve = staticmethod(hm.resolve_coin)
        round_px = staticmethod(hm.round_price)
        round_sz = staticmethod(hm.round_size)
        accepted = staticmethod(he.order_accepted)

        @staticmethod
        def cloid(sid, intent):
            return hx.client_order_id(f"{pre}:{sid}", intent, "")

        @staticmethod
        def _claim_id(sid):
            # per ACCOUNT: every book (the owner's, each data owner's) places its own entry
            return f"{pre}:{ha.account_address().lower()}:{sid}"

        def claim(self, sid):
            """Legacy testnet claim. Mainnet always uses claim_strict."""
            return hx.claim_order(self._claim_id(sid), "open1d", "")

        def claim_strict(self, sid):
            """The entry claim with no local-file fallback: raises when KV cannot answer."""
            import kv as _kv
            return _kv.claim_durable(hx.order_ledger_key(self._claim_id(sid), "open1d", ""),
                                     ttl_seconds=120 * 86_400)

        def claim_tp1_watch(self, sid, intent):
            import kv as _kv
            key = hx.order_ledger_key(self._claim_id(sid), intent, "")
            return _kv.claim_durable(key, ttl_seconds=120 * 86_400)

        def release(self, sid):
            try:
                import kv as _kv
                _kv.release(hx.order_ledger_key(self._claim_id(sid), "open1d", ""))
            except Exception:                            # noqa: BLE001
                pass
    return IO()
