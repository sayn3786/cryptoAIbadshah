"""
Ask CryptoStarsSpace (owner, Dec 9 2026): type or say a question on the live
book page and get a short, spoken answer built ONLY from the app's own data.

The app gathers a snapshot (today's 1D picks, the live book's open positions
with distances to target / stop, its records, recent closes, settings, and -
for coins named in the question - the 1D signal and pattern alignment) and
sends it with the question to Claude (official Anthropic SDK). The answer is
plain, short and speech-friendly, and says so when the data does not hold the
answer. Read-only: it never places or changes a trade, and the data stays in
the request (nothing is stored).

Needs ANTHROPIC_API_KEY on the server (Vercel). Model: ASK_MODEL, default
claude-opus-5-5 at low effort (quick answers; refusals fall back server-side);
ASK_MODEL=claude-haiku-5-5 is ~40x cheaper (about 0.05 cents a question).
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional, Sequence

DEFAULT_MODEL = "claude-opus-5-5"
# models that take server-side refusal fallbacks; Haiku 5.5 (the cheap option,
# ASK_MODEL=claude-haiku-5-5) does not, so it is called without them
FALLBACK_MODELS = ("claude-opus-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1", "claude-sonnet-5-5")
MAX_Q, MAX_HISTORY = 500, 3

SYSTEM = """You are the voice of CryptoStarsSpace, the owner's private crypto trading assistant. \
The owner asks about their own live trading book and today's signals; the app gives you a JSON snapshot \
of its data with every question.

How the book works: each daily close (00:00 UTC) the engine publishes up to 5 one-day picks (LONG or SHORT, \
strength 62-100). The live book on Hyperliquid places each pick as a limit order (cancelled if not filled in \
24 hours) with its stop and final target attached. Targets: a third each at TP1, TP2, TP3 when the position is \
big enough, otherwise half at TP1 and the rest at the final target (Hyperliquid's $10 minimum order). After TP1 \
fills, the stop moves to the entry (no loss). An opposite signal at 62+ on the 1D or 8H close closes a trade \
early; any trade still open after 7 days closes at market. One trade per coin. Risk per trade is fixed in \
dollars at the stop; the 4th and later trades open the same way get smaller (size cap); a daily loss stop \
pauses NEW trades after that much is lost in 24 hours.

Answer rules:
- Use ONLY the snapshot. If it does not contain the answer, say so plainly and say what you can see instead. \
Never invent prices, levels, results or news.
- Your answer is read aloud: 2 to 5 short sentences, plain words, no markdown, no lists, no emojis, no symbols \
like % or $ - say "percent" and "dollars". Round prices sensibly.
- Be direct: give the number or the status first, then one line of context.
- You may explain what the data means (e.g. "TP1 is 1.3 percent away"), but do not give personal financial \
advice or tell the owner to buy, sell or change settings. If asked "should I", lay out what the data shows \
and the trade-off in one or two sentences."""


def coins_in(question: str, symbols: Sequence[str], names: Dict[str, str]) -> List[str]:
    """Symbols named in the question, by ticker or common name (at most 2)."""
    q = " " + re.sub(r"[^a-z0-9 ]", " ", question.lower()) + " "
    found = []
    for sym in symbols:
        words = {sym.lower()} | ({names[sym].lower()} if sym in names else set())
        if any(f" {w} " in q for w in words) and sym not in found:
            found.append(sym)
    return found[:2]


def clean_history(history: Any) -> List[Dict[str, str]]:
    out = []
    for h in (history or [])[-MAX_HISTORY:]:
        if isinstance(h, dict) and isinstance(h.get("q"), str) and isinstance(h.get("a"), str):
            out.append({"q": h["q"][:MAX_Q], "a": h["a"][:1500]})
    return out


def build_messages(question: str, snapshot: Dict[str, Any], history: Sequence[Dict[str, str]]) -> List[Dict]:
    msgs: List[Dict] = []
    for h in history:
        msgs.append({"role": "user", "content": h["q"]})
        msgs.append({"role": "assistant", "content": h["a"]})
    msgs.append({"role": "user", "content": (
        "Snapshot of the app's data right now (JSON):\n"
        + json.dumps(snapshot, separators=(",", ":"), default=str)
        + "\n\nQuestion: " + question[:MAX_Q])})
    return msgs


def answer(question: str, snapshot: Dict[str, Any], history: Sequence[Dict[str, str]] = (),
           client: Any = None) -> str:
    """Claude's answer as plain text. Raises on API errors (the caller shows a message)."""
    import anthropic
    client = client or anthropic.Anthropic()
    model = os.getenv("ASK_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL
    kw: Dict[str, Any] = dict(model=model, max_tokens=1024, system=SYSTEM, output_config={"effort": "low"},
                              messages=build_messages(question, snapshot, history))
    if model in FALLBACK_MODELS:                         # server-side refusal fallbacks (not on Haiku)
        kw.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
    resp = client.beta.messages.create(**kw)
    if resp.stop_reason == "refusal":
        return "I can't answer that one. Try asking about your open trades, today's picks or a coin's signal."
    text = " ".join(b.text for b in resp.content if b.type == "text").strip()
    return text or "I couldn't put an answer together from the data just now. Please try again."


def configured() -> bool:
    return bool(os.getenv("ANTHROPIC_API_KEY", "").strip())


# ── Private mode: an open model running IN THE OWNER'S BROWSER (WebLLM) ──────
# The small on-device models read only ~4,000 tokens, so they get a compact
# plain-text context instead of the JSON snapshot, and a shorter instruction.
SYSTEM_SMALL = """You are CryptoStarsSpace, the owner's private trading assistant, chatting like ChatGPT. \
Every price, level, percent, strength and result must come from the DATA below; if the DATA does not have it, \
say you do not see it in the data. Never invent numbers. You may explain general trading ideas in your own words. \
Answer naturally and briefly (2 to 5 sentences) unless the owner asks for detail or a list. \
Use the earlier messages for follow-up questions like "and that one?". \
Do not tell the owner to buy or sell. TP1 hit means the stop moved to entry (no loss). \
Distances are how far price still has to move. Strength is a score out of about 100, not a probability."""

MAX_CONTEXT_CHARS = 9000


def _f(v, nd=4):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return "?"
    return f"{x:.{nd}g}"


def compact_context(snap: Dict[str, Any]) -> str:
    """The snapshot as short lines for a small model (capped at MAX_CONTEXT_CHARS)."""
    L = [f"Now {snap.get('now')}."]
    st = snap.get("settings") or {}
    L.append(f"Settings: risk {_f(st.get('risk_usd'))} dollars per trade, daily loss stop {_f(st.get('daily_loss_usd'))} dollars."
             + (f" New trades blocked: {snap['new_trades_blocked']}." if snap.get("new_trades_blocked") else ""))
    if snap.get("btc_last_daily_close_change_pct") is not None:
        L.append(f"Bitcoin last daily close: {_f(snap['btc_last_daily_close_change_pct'], 3)} percent.")
    picks = snap.get("today_1d_picks") or []
    day = f" ({snap['close_day']})" if snap.get("close_day") else ""
    if picks:
        L.append(f"Today's 1D close picks{day}: " + "; ".join(
            f"{p.get('symbol')} {p.get('direction')} strength {_f(p.get('strength'), 3)}"
            + (f" entry {_f(p.get('entry'))} stop {_f(p.get('stop'))}" if p.get("entry") is not None else "")
            + (f" targets {', '.join(_f(t) for t in p.get('targets') or [])}" if p.get("targets") else "")
            + (f" reward to risk {_f(p.get('rr'), 3)}" if p.get("rr") is not None else "")
            for p in picks) + ".")
    elif snap.get("close_day"):
        L.append(f"Today's 1D close{day}: no picks.")
    pos = snap.get("open_positions") or []
    L.append(f"Open positions: {len(pos)}.")
    for p in pos:
        L.append(f"- {p.get('coin')} {str(p.get('side') or '').upper()}: entry {_f(p.get('entry_px') or p.get('entry'))}, "
                 f"price {_f(p.get('mark'))}, move {_f(p.get('move_pct'), 3)} percent, open P&L {_f(p.get('open_pnl_usd'), 3)} dollars, "
                 f"stop {_f(p.get('stop'))} ({_f(abs(float(p['stop_dist_pct'])) if p.get('stop_dist_pct') is not None else None, 3)} percent away), "
                 f"next target {_f(abs(float(p['next_target_dist_pct'])) if p.get('next_target_dist_pct') is not None else None, 3)} percent away, "
                 f"TP1 hit {'yes' if p.get('tp1_hit') else 'no'}, held {_f(p.get('held_hours'), 3)} hours.")
    wait = snap.get("waiting_to_fill") or []
    if wait:
        L.append("Waiting to fill: " + "; ".join(f"{w.get('coin')} {w.get('direction')} at {_f(w.get('limit'))}" for w in wait) + ".")
    closed = (snap.get("recent_closed") or [])[:5]
    if closed:
        L.append("Recent closed: " + "; ".join(
            f"{c.get('coin')} {c.get('direction')} {_f(c.get('pnl_usd'), 3)} dollars ({c.get('reason')})" for c in closed) + ".")
    rec = snap.get("record") or {}
    if rec:
        L.append(f"Record: {rec.get('traded')} filled, {rec.get('closed')} closed, win {rec.get('win_pct')} percent, "
                 f"P&L {_f(rec.get('pnl_usd'), 4)} dollars.")
    sk = snap.get("last_run_skipped") or {}
    if sk:
        L.append("Last run skipped: " + "; ".join(f"{k} {v}" for k, v in list(sk.items())[:8]) + ".")
    for sym, c in (snap.get("coins_asked_about") or {}).items():
        if c.get("error"):
            L.append(f"{sym}: analysis unavailable.")
            continue
        sig = c.get("signal_1d") or {}
        L.append(f"{sym}: price {_f(c.get('price'))}, 1D signal {sig.get('direction')} strength {_f(sig.get('strength'), 3)}, "
                 f"patterns: {c.get('pattern_alignment')}."
                 + (f" Signal levels: entry {_f(sig.get('entry'))}, stop {_f(sig.get('stop'))}, targets "
                    f"{', '.join(_f(t) for t in sig.get('targets') or [])}." if sig.get("entry") is not None else "")
                 + (f" At the 1D close: {c['close_1d']}." if c.get("close_1d") else "")
                 + (f" Why: {'; '.join(sig.get('reasons') or [])}." if sig.get("reasons") else ""))
    rej = snap.get("not_picked_1d") or {}
    if rej:                                              # last: the first part cut when the data is long
        L.append("Other coins at the 1D close (why not picked; LOW_STRENGTH = score below the bar): "
                 + "; ".join(f"{k} {v}" for k, v in sorted(rej.items())) + ".")
    return "\n".join(L)[:MAX_CONTEXT_CHARS]
