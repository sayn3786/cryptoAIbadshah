"""
Spoken insight for the dashboard's Listen button (owner, Dec 9 2026).

On demand only (the owner presses Listen): a short, speech-friendly summary of
  - the latest daily close: BTC's day, today's 1D picks
  - the live 1D book: open trades, open P&L, which trade is nearest its first
    target and which is nearest its stop, TP1 hits (stop at entry)
Pure text builders (tested without network) + one ElevenLabs text-to-speech
call (ELEVENLABS_API_KEY / ELEVENLABS_VOICE_ID, the keys the video feature
already uses; ELEVENLABS_MODEL optional). Without a key the page speaks the
text with the phone's own voice. Read-only: never places or changes a trade.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Sequence

NAMES = {"BTC": "Bitcoin", "ETH": "Ethereum", "SOL": "Solana", "XRP": "X R P", "BNB": "B N B",
         "ADA": "Cardano", "AVAX": "Avalanche", "LINK": "Chainlink", "TRX": "Tron", "TAO": "Bittensor",
         "HYPE": "Hyperliquid", "DOGE": "Dogecoin", "SHIB": "Shiba", "FET": "Fetch", "TNSR": "Tensor",
         "RENDER": "Render", "SUI": "Sui", "LTC": "Litecoin", "NEAR": "Near", "kSHIB": "Shiba"}
DEFAULT_MODEL = "eleven_flash_v2_5"
MAX_CHARS = 1200


def _n(sym: Any) -> str:
    s = str(sym or "").upper().replace("USDT", "")
    return NAMES.get(s, " ".join(s) if len(s) <= 3 else s.title())


def _pct(v: Optional[float], signed: bool = True) -> str:
    if v is None:
        return "an unknown amount"
    x = abs(float(v))
    word = "" if not signed else ("up " if v > 0 else "down " if v < 0 else "")
    return f"{word}{x:.1f} percent"


def _usd(v: Optional[float]) -> str:
    if v is None:
        return "an unknown amount"
    x = float(v)
    sign = "plus " if x > 0 else "minus " if x < 0 else ""
    return f"{sign}{abs(x):.2f} dollars"


def close_text(picks: Sequence[Dict], btc_change_pct: Optional[float], day_label: str) -> str:
    parts = [f"Daily close, {day_label}."]
    if btc_change_pct is not None:
        parts.append(f"Bitcoin closed the day {_pct(btc_change_pct)}.")
    if not picks:
        parts.append("There are no 1 D picks today.")
        return " ".join(parts)
    longs = [p for p in picks if p.get("direction") == "LONG"]
    shorts = [p for p in picks if p.get("direction") == "SHORT"]
    side = []
    if shorts:
        side.append(f"{len(shorts)} short{'s' if len(shorts) > 1 else ''}: " + ", ".join(_n(p.get('symbol')) for p in shorts))
    if longs:
        side.append(f"{len(longs)} long{'s' if len(longs) > 1 else ''}: " + ", ".join(_n(p.get('symbol')) for p in longs))
    parts.append(f"Today's 1 D picks are {len(picks)}. " + ". ".join(side) + ".")
    top = max(picks, key=lambda p: float(p.get("strength") or 0))
    parts.append(f"The strongest is {_n(top.get('symbol'))} {str(top.get('direction') or '').lower()}, "
                 f"at strength {round(float(top.get('strength') or 0))}.")
    return " ".join(parts)


def tp1_hit(p: Dict, r: Dict) -> bool:
    """The live position is smaller than what filled AND TP1's own order is gone
    (a partly filled ENTRY is smaller too, but its TP1 still rests)."""
    size0, now = float(r.get("size") or 0), abs(float(p.get("size") or 0))
    tps = [float(t) for t in (r.get("tps") or []) if t]
    live = [float(t) for t in (p.get("tp_all_px") or []) if t]
    tp1_live = bool(tps) and any(abs(t - tps[0]) / tps[0] < 0.002 for t in live)
    return bool(size0 and now and now < size0 * 0.97 and not tp1_live)


def book_text(positions: Sequence[Dict], book: Sequence[Dict], blocked: Optional[str] = None) -> str:
    if not positions:
        return "Your live book has no open trades right now."
    sides = {}
    for p in positions:
        sides[str(p.get("side") or "").lower()] = sides.get(str(p.get("side") or "").lower(), 0) + 1
    desc = " and ".join(f"{k} {s}{'s' if k > 1 else ''}" for s, k in sides.items() if s)
    pnl = sum(float(p.get("unrealized_pnl_usd") or 0) for p in positions)
    parts = [f"Your live book has {len(positions)} open trades, {desc}. Open profit and loss is {_usd(pnl)}."]
    by_coin = {str(r.get("coin") or "").upper(): r for r in book if r.get("state") == "open"}
    hit = [_n(p.get("coin")) for p in positions
           if tp1_hit(p, by_coin.get(str(p.get("coin") or "").upper()) or {})]
    if hit:
        parts.append(f"T P 1 has been hit on {', '.join(hit)}, so those stops sit at entry.")
    near_tp = [p for p in positions if p.get("tp_dist_pct") is not None]
    if near_tp:
        best = min(near_tp, key=lambda p: abs(float(p["tp_dist_pct"])))
        parts.append(f"Closest to its next target is {_n(best.get('coin'))}, {_pct(abs(float(best['tp_dist_pct'])), False)} away.")
    near_sl = [p for p in positions if p.get("sl_dist_pct") is not None]
    if near_sl:
        worst = min(near_sl, key=lambda p: abs(float(p["sl_dist_pct"])))
        d = abs(float(worst["sl_dist_pct"]))
        parts.append(f"Closest to its stop is {_n(worst.get('coin'))}, {_pct(d, False)} away"
                     + (", so keep an eye on it." if d < 2 else "."))
    if blocked:
        parts.append("New trades are paused right now." if blocked == "PAUSED"
                     else "The drift alarm is on: live results fell well below the backtest, so new trades are stopped."
                     if blocked == "DRIFT" else "The daily loss stop is hit, so no new trades today.")
    return " ".join(parts)


def script(close: str, book: str) -> str:
    text = " ".join(x for x in (close, book) if x).strip()
    return text[:MAX_CHARS]


def tts_configured() -> bool:
    return bool(os.getenv("ELEVENLABS_API_KEY", "").strip() and os.getenv("ELEVENLABS_VOICE_ID", "").strip())


def tts(text: str, session: Any = None) -> bytes:
    """MP3 bytes from ElevenLabs. Raises on any failure (the page then uses the phone's voice)."""
    import requests
    voice = os.getenv("ELEVENLABS_VOICE_ID", "").strip()
    r = (session or requests).post(
        f"https://api.elevenlabs.io/v1/text-to-speech/{voice}",
        headers={"xi-api-key": os.getenv("ELEVENLABS_API_KEY", "").strip(), "Accept": "audio/mpeg"},
        json={"text": text, "model_id": os.getenv("ELEVENLABS_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL},
        timeout=40)
    r.raise_for_status()
    if not r.content:
        raise RuntimeError("empty audio")
    return r.content
