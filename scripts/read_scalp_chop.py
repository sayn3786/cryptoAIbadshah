"""Cookie-free reader. Local journal only, no redirects and no trading endpoints."""
import json
import math
import re
import sys
from datetime import datetime, timezone
from http.client import HTTPSConnection
from pathlib import Path

FILE = Path.home()/".config"/"cryptostars"/"scalp-ml-read"
HOST = "cryptomarket-sigma.vercel.app"


def read_chop():
    if FILE.is_symlink() or FILE.stat().st_mode & 0o077:
        raise PermissionError("private credential required")
    token = FILE.read_text().strip()
    if not re.fullmatch("mlread_[a-f0-9]{64}", token):
        raise ValueError("invalid credential")
    con = HTTPSConnection(HOST, timeout=30)
    try:
        con.request("GET", "/api/hl/scalp/chop-monitor", headers={"Authorization": "Bearer " + token})
        response = con.getresponse()
        if response.status != 200:
            raise SystemExit(f"Monitor HTTP {response.status}")
        return json.loads(response.read(4_000_000))
    finally:
        con.close()


JOURNAL = Path(__file__).resolve().parents[2]/"research-artifacts"/"scalp-chop-shadow"/"journal.json"


def slot(at):
    return int(datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp())//900*900


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def merge(j, data, rf):
    if data["network"] != "testnet" or not data["runs"]:
        raise ValueError("missing testnet history")
    signals = j["signals"]
    warnings = set()
    cursor = slot(j["last_run"])
    previous = cursor
    gaps = []
    if (data["floor"], data["margin"], data["expiry_hours"]) != (105, 150, 8) or data["applied"] is not False:
        warnings.add("settings changed")

    def record(row, value=None):
        name, side, t = row["symbol"], row["direction"], row["slot"]
        if not name or side not in ("LONG", "SHORT") or type(t) is not int or t % 900000:
            raise ValueError("invalid key")
        item = signals.setdefault(f"{name}:{side}:{t}", dict(chop=None, entered=False, net_usd=None))
        if value is not None:
            if not 0 <= value <= 100:
                raise ValueError("invalid CHOP")
            if item["chop"] not in (None, value):
                warnings.add("CHOP conflict")
            else:
                item["chop"] = value
        return item

    for run in sorted(data["runs"], key=lambda r: r["at"]):
        t = slot(run["at"])
        if t > cursor:
            if t > cursor+900:
                gaps.append([iso(cursor+900), iso(t-900), (t-cursor)//900-1])
            cursor = t
            j["runs"] += 1
            j["last_run"] = iso(int(datetime.fromisoformat(run["at"]).timestamp()))
        if run["setups"] != len(run["details"]):
            warnings.add("incomplete setup details")
        for d in run["details"]:
            if d["applied"] is not False:
                warnings.add("CHOP application changed or unknown")
            if d["threshold"] == 105 and d["score"] >= 105:
                record(d, d["chop"])
    if max(slot(r["at"]) for r in data["runs"]) < previous:
        raise ValueError("stale history")
    entries = {}
    for a in data["audit"]:
        if a["event"] != "entry" or not a["coin"] or (a["score"] or 0) < 105:
            continue
        if a["slot"]//1000 <= previous and f'{a["symbol"]}:{a["direction"]}:{a["slot"]}' not in signals:
            continue
        item = record(a)
        item["entered"] = True
        entries[a["coin"], a["direction"], a["slot"]] = item
    for a in data["audit"]:
        if a["event"] != "exit" or a["net"] is None:
            continue
        item = entries.get((a["coin"], a["direction"], a["slot"]))
        if item is None:
            if a["slot"]//1000 > previous:
                warnings.add("unmatched exit")
            continue
        if item["net_usd"] not in (None, a["net"]):
            warnings.add("net conflict")
        else:
            item["net_usd"] = a["net"]
    recovered = 0
    for e in rf:
        item = signals.get(f'{e["symbol"]}:SHORT:{e["slot"]}')
        if item and item["entered"] and item["chop"] is None and e["features"].get("chop") is not None:
            record(dict(e, direction="SHORT"), e["features"]["chop"])
            item["source"] = "rf"
            recovered += 1
    j["gaps"].extend(gaps)
    j.update(check_utc=datetime.now(timezone.utc).isoformat(), coverage="See gaps for unavailable scan slots",
             floor=data["floor"], margin=data["margin"], expiry_hours=data["expiry_hours"],
             chop_applied=data["applied"])
    groups = {}
    for v in signals.values():
        k = "missing" if v["chop"] is None else "below55" if v["chop"] < 55 else "atLeast55"
        g = groups.setdefault(k, dict(setups=0, entries=0, closed=0, wins=0, net=0))
        g["setups"] += 1
        g["entries"] += int(v["entered"])
        if v["entered"] and v["net_usd"] is not None:
            g["closed"] += 1
            g["wins"] += int(v["net_usd"] > 0)
            g["net"] = round(g["net"]+v["net_usd"], 6)
    total = sum(g["closed"] for g in groups.values())
    return dict(groups=groups, closed=total, recovered=recovered, new_gaps=gaps,
                last_run=j["last_run"], warnings=sorted(warnings), floor=j["floor"],
                margin=j["margin"], expiry=j["expiry_hours"], applied=j["chop_applied"])


if __name__ == "__main__":
    import tempfile
    import read_scalp_ml
    try:
        original = JOURNAL.read_bytes()
        journal = json.loads(original)
        data = read_chop()
        rf = read_scalp_ml.read()["rf"]["events"] if "--recover" in sys.argv else []
        result = merge(journal, data, rf)
        if "--update" in sys.argv:
            with tempfile.NamedTemporaryFile(dir=JOURNAL.parent, mode="w", delete=False) as tmp:
                json.dump(journal, tmp, indent=2, allow_nan=False)
            if original != JOURNAL.read_bytes():
                raise RuntimeError("journal changed")
            Path(tmp.name).replace(JOURNAL)
        print(json.dumps(result, allow_nan=False))
    except Exception as exc:
        raise SystemExit("CHOP monitor unavailable: " + type(exc).__name__) from None
