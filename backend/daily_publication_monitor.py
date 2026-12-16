"""Daily close publication diagnostics. Never issue a claim or send a message."""
from datetime import timedelta, timezone
import json
import logging
import requests

LOG = logging.getLogger(__name__)


def _category(exc):
    if isinstance(exc, (requests.Timeout, TimeoutError)):
        return "timeout"
    if isinstance(exc, (requests.ConnectionError, ConnectionError)):
        return "connection"
    message = str(exc).lower()
    if message == "durable_claim_unavailable":
        return "unconfigured"
    if any(term in message for term in ("quota", "max requests", "command limit",
                                         "monthly limit", "max commands")):
        return "quota"
    if message.startswith("http 429"):
        return "rate_limited"
    if message.startswith(("http 401", "http 403")) or "noperm" in message:
        return "access_denied"
    if message.startswith("http 5"):
        return "provider_5xx"
    if isinstance(exc, ValueError) or message == "malformed kv response":
        return "invalid_response"
    return "unknown"


def emit(outcome, exc=None):
    # Never serialize the exception, URL, destination, payload or signal IDs.
    try:
        event = {"event": "daily_publication", "outcome": outcome}
        if exc is not None:
            event["kv_category"] = _category(exc)
        level = logging.INFO if outcome in ("accepted", "duplicate_claim") else logging.WARNING
        LOG.log(level, json.dumps(event))
    except Exception:
        pass  # Diagnostics cannot change delivery or retry behavior.


SQL = """
WITH per_signal AS (
  SELECT s.id, (s.generated_at AT TIME ZONE 'UTC')::date AS day,
         count(a.id) > 0 AS attempted,
         count(*) FILTER (WHERE r.outcome = 'ACCEPTED') > 0 AS accepted,
         count(*) FILTER (WHERE a.id IS NOT NULL AND
             (r.outcome IS NULL OR r.outcome = 'UNKNOWN')) > 0 AS unresolved,
         count(*) FILTER (WHERE r.outcome = 'REJECTED') > 0 AS rejected
  FROM signals s
  LEFT JOIN publication_attempt_signals l ON l.signal_id = s.id
  LEFT JOIN publication_attempts a ON a.id = l.attempt_id
       AND a.environment = s.environment AND a.channel = 'telegram'
  LEFT JOIN publication_receipts r ON r.attempt_id = a.id
  WHERE s.environment = :env AND s.strategy_name = 'close_top5'
    AND s.timeframe = '1D' AND s.generated_at >= :start AND s.generated_at <= :now
  GROUP BY s.id, s.generated_at
)
SELECT day, count(*) AS generated,
       count(*) FILTER (WHERE NOT attempted) AS no_attempt,
       count(*) FILTER (WHERE accepted) AS accepted,
       count(*) FILTER (WHERE unresolved) AS unresolved,
       count(*) FILTER (WHERE rejected) AS rejected
FROM per_signal GROUP BY day ORDER BY day DESC
"""


def report(session, env, now):
    from sqlalchemy import text
    now = now.astimezone(timezone.utc)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    rows = session.execute(text(SQL), {"env": env, "start": today - timedelta(days=6),
                                       "now": now}).mappings()
    by_day = {r["day"]: dict(r) for r in rows}
    days = []
    for i in range(7):
        start = today - timedelta(days=i)
        row = by_day.get(start.date(), dict(generated=0, no_attempt=0, accepted=0,
                                            unresolved=0, rejected=0))
        if not row["generated"]:
            status = "no_signals"
        elif row["accepted"] == row["generated"]:
            status = "accepted"
        elif now < start + timedelta(hours=1):
            status = "pending"
        elif row["accepted"]:
            status = "partial"
        elif row["no_attempt"] == row["generated"]:
            status = "no_attempt"
        else:
            status = "no_acceptance"
        days.append(dict(row, day=start.date().isoformat(), status=status))
    return {"environment": env, "as_of": now.isoformat(), "days": days}
