"""Cookie-free reader. No arguments, no redirects and no trading endpoints."""
import json
import math
import re
import sys
from datetime import datetime, timedelta, timezone
from http.client import HTTPSConnection
from pathlib import Path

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
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"backend"))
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
    out["unmatched_audit"] = [k for k in audit if k[1] >= 1798102800000 and k not in seen]
    return out


if __name__ == "__main__":
    try:
        print(json.dumps(check(read()), allow_nan=False))
    except Exception as exc:
        raise SystemExit("Monitor unavailable: " + type(exc).__name__) from None
