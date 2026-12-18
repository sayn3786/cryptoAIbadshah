"""Explicitly injected pilot caller. No scheduler, activation flag or credentials.

Admission affects observation only, never trading eligibility. Claim failure or
duplicate admission runs the original market workflow without capture. Durable
claims are never released or retried, including on ambiguous storage failure.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import re

from scalp_order_observation import BufferedCapture, persist


def account_preflight(expected_hash):
    """Compare only in-memory configuration. No venue/DB/KV/key access.

    The admin caller supplies a public-address digest; the response deliberately
    omits both the configured address and its digest. A match is configuration
    consistency, not ownership or venue verification and never admits a pilot.
    """
    if not isinstance(expected_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_hash):
        raise ValueError("INVALID_ACCOUNT_HASH")
    import deploy_context
    import hl_account
    address = hl_account.account_address()
    configured = (isinstance(address, str)
                  and re.fullmatch(r"0x[0-9a-fA-F]{40}", address) is not None)
    checks = {
        "production_environment": deploy_context.environment() == "production",
        "testnet_network": hl_account._env() == "testnet",
        "scalp_account_context": hl_account.scope_tag() == "",
        "account_configured": bool(configured),
        "account_matches": bool(configured and
            hashlib.sha256(address.lower().encode()).hexdigest() == expected_hash),
    }
    return {"ok": all(checks.values()), "read_only": True,
            "activates_collection": False, "checks": checks}


def storage_preflight():
    """Direct Redis PING only: no fallback, claims, writes or credential output."""
    import kv
    result = {"ok": False, "read_only": True, "activates_collection": False,
              "kv_configured": kv.kv_enabled(), "redis_ping_ok": False,
              "claim_write_permissions_verified": False}
    if not result["kv_configured"]:
        result["error_code"] = "DURABLE_STORE_NOT_CONFIGURED"
        return result
    try:
        result["redis_ping_ok"] = kv._kv_cmd("PING") == "PONG"
    except Exception:
        pass  # Provider exceptions can contain credential-bearing URLs.
    result["ok"] = result["redis_ping_ok"]
    if not result["ok"]:
        result["error_code"] = "DURABLE_STORE_UNAVAILABLE"
    return result


def claim_permission_probe():
    """One disposable 60-second key, never an observation admission key."""
    import uuid
    import kv
    result = {"ok": False, "read_only": False, "activates_collection": False,
              "claim_write_permissions_verified": False}
    if not kv.kv_enabled():
        result["error_code"] = "DURABLE_STORE_NOT_CONFIGURED"
        return result
    key = "scalp-readiness-probe:" + uuid.uuid4().hex
    try:
        if kv._kv_cmd("SET", key, "1", "NX", "EX", 60) != "OK":
            raise RuntimeError("PROBE_NOT_CREATED")
        ttl = kv._kv_cmd("TTL", key)
        if type(ttl) is not int or not 0 < ttl <= 60:
            raise RuntimeError("PROBE_EXPIRY_UNVERIFIED")
        if kv._kv_cmd("SET", key, "1", "NX", "EX", 60) is not None:
            raise RuntimeError("PROBE_NX_UNVERIFIED")
        result["ok"] = result["claim_write_permissions_verified"] = True
    except Exception:
        result["error_code"] = "CLAIM_PERMISSION_PROBE_FAILED"
    return result  # No delete/retry; Redis expires the isolated probe key.


@dataclass(frozen=True)
class PilotScope:
    environment: str
    account_hash: str
    symbol: str
    slot_ms: int
    starts_at: datetime
    ends_at: datetime

    def __post_init__(self):
        if (not isinstance(self.environment, str)
                or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", self.environment)
                or self.environment == "unknown"
                or not isinstance(self.account_hash, str)
                or not re.fullmatch(r"[a-f0-9]{64}", self.account_hash)
                or not isinstance(self.symbol, str)
                or not re.fullmatch(r"[A-Z0-9]{1,20}", self.symbol)
                or type(self.slot_ms) is not int or self.slot_ms <= 0):
            raise ValueError("INVALID_PILOT_SCOPE")
        if (not isinstance(self.starts_at, datetime)
                or not isinstance(self.ends_at, datetime)
                or self.starts_at.utcoffset() is None or self.ends_at.utcoffset() is None
                or not 0 < (self.ends_at - self.starts_at).total_seconds() <= 3600):
            raise ValueError("INVALID_PILOT_WINDOW")

    @property
    def claim_key(self):
        # Deliberately excludes the window: changing it cannot readmit a cohort.
        return (f"scalp-observation:testnet:{self.environment}:"
                f"{self.account_hash}:{self.symbol}:{self.slot_ms}")


class PilotCaller:
    """Wrap one existing market call with optional, bounded observation.

    Supply the reviewed SQLAlchemy engine explicitly. Constructing this object
    does not claim, connect or send. report receives count/status-only local
    telemetry after the complete workflow, and cannot change its result.
    """

    def __init__(self, *, scope, engine, report=None, clock=None):
        if not isinstance(scope, PilotScope) or not callable(getattr(engine, "begin", None)):
            raise ValueError("INVALID_PILOT_DEPENDENCIES")
        self.scope = scope
        self.engine = engine
        self.report = report
        self._target_status = None
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def _in_scope(self, setup, acct):
        import deploy_context
        import hl_account
        address = hl_account.account_address()
        return (
            deploy_context.environment() == self.scope.environment
            and hl_account._env() == "testnet"
            and hl_account.scope_tag() == ""
            and isinstance(address, str)
            and re.fullmatch(r"0x[0-9a-fA-F]{40}", address) is not None
            and isinstance(acct, dict) and acct.get("configured") is True
            and acct.get("env") == "testnet"
            and str(acct.get("address", "")).lower() == address.lower()
            and hashlib.sha256(address.lower().encode()).hexdigest() == self.scope.account_hash
            and setup.get("symbol") == self.scope.symbol
            and type(setup.get("slot_ms")) is int
            and setup["slot_ms"] == self.scope.slot_ms
            and self.scope.starts_at <= self.clock() < self.scope.ends_at
        )

    def run_market(self, market, setup, *, acct, **kwargs):
        # Caller-supplied observers must not be combined or silently overridden.
        if "observation_capture" in kwargs or "observation_order_functions" in kwargs:
            raise ValueError("PILOT_OBSERVER_CONFLICT")
        status = {"admission": "OUT_OF_SCOPE", "flush_status": "NOT_RUN", "event_count": 0}
        capture = None
        try:
            if self._in_scope(setup, acct):
                import kv
                # Outlives the entire one-hour window. There is no release path.
                claimed = kv.claim_durable(self.scope.claim_key, ttl_seconds=172800)
                status["admission"] = "CLAIMED" if claimed else "DUPLICATE"
                # The claim can block; recheck expiry/account before injection.
                if claimed and self._in_scope(setup, acct):
                    def flush(batch):
                        status["event_count"] = len(batch)
                        with self.engine.begin() as connection:
                            for event in batch:
                                persist(event, connection)
                    capture = BufferedCapture(
                        flush=flush, environment=self.scope.environment,
                        account_hash=self.scope.account_hash, symbol=self.scope.symbol,
                        slot_ms=self.scope.slot_ms, starts_at=self.scope.starts_at,
                        ends_at=self.scope.ends_at, clock=self.clock)
                elif claimed:
                    status["admission"] = "SCOPE_CHANGED"
        except Exception:
            status["admission"] = "ADMISSION_FAILED"
        try:
            if capture is None:
                return market(setup, acct=acct, **kwargs)
            return market(setup, acct=acct, observation_capture=capture, **kwargs)
        finally:
            if capture is not None:
                status["flush_status"] = capture.flush_status
            # Per-invocation summary only. Other symbols cannot overwrite it.
            if (isinstance(setup, dict) and setup.get("symbol") == self.scope.symbol
                    and setup.get("slot_ms") == self.scope.slot_ms):
                self._target_status = dict(status)
            if self.report is not None:
                try:
                    self.report(dict(status))
                except Exception:
                    pass


    def scan_status(self, found, filtered, new, skipped, hl):
        """Return only bounded diagnostics for the configured symbol and slot."""
        def matches(group):
            return any(s.get("symbol") == self.scope.symbol and
                       s.get("slot_ms") == self.scope.slot_ms for s in group)

        if self._target_status is not None:
            return dict(stage="MARKET_CALLED", **self._target_status)
        if self.scope.symbol in skipped:
            return dict(stage="SYMBOL_SKIPPED")
        if not matches(found):
            return dict(stage="NO_MATCHING_SETUP")
        if not matches(filtered):
            return dict(stage="SESSION_OR_LEAN_FILTER")
        if not matches(new):
            return dict(stage="SIGNAL_NOT_CLAIMED")
        if hl.get("ok") is False:
            return dict(stage="RUNNER_ERROR")
        if hl.get("ran") is False:
            return dict(stage="RUNNER_SKIPPED")
        for decision in hl.get("decisions", []):
            if decision.get("symbol") == self.scope.symbol:
                if decision.get("decision") == "rejected":
                    return dict(stage="ENTRY_REJECTED")
                if decision.get("decision") in ("managed", "flip", "close"):
                    return dict(stage="EXISTING_POSITION")
        return dict(stage="NO_MARKET_CALLBACK")


def configured_pilot():
    """Optional scheduler injection. Absent/invalid approval preserves trading.

    Configuration is server-side only; never read from an HTTP request. No
    Redis claim or database connection is made while constructing the caller.
    """
    import json
    import os
    raw = os.getenv("SCALP_OBSERVATION_COHORT_JSON", "")
    if not raw or len(raw) > 8192:
        return None
    try:
        config = json.loads(raw)
        if not isinstance(config, dict) or any(config.get(k) is not True for k in
                ("collection_enabled", "activation_approved", "scheduled")):
            return None
        if any(not isinstance(config.get(k), str) or not config[k].strip()
               for k in ("operator", "approval_reference")):
            return None
        if (config.get("environment") != "production" or config.get("network") != "testnet"
                or type(config.get("max_captured_workflows")) is not int
                or config.get("max_captured_workflows") != 1
                or type(config.get("max_events")) is not int
                or config.get("max_events") != 8
                or config.get("required_migration") != "027"
                or config.get("training_eligible") is not False):
            return None
        scope = PilotScope(
            environment=config["environment"], account_hash=config["account_hash"],
            symbol=config["symbol"], slot_ms=config["slot_ms"],
            starts_at=datetime.fromisoformat(config["starts_at"]),
            ends_at=datetime.fromisoformat(config["ends_at"]))
        now = datetime.now(timezone.utc)
        if (not scope.starts_at <= now < scope.ends_at
                or int(scope.starts_at.timestamp() * 1000) != scope.slot_ms
                or scope.slot_ms % 900000 != 0
                or (scope.ends_at - scope.starts_at).total_seconds() > 900
                or not account_preflight(scope.account_hash)["ok"]):
            return None
        import db
        return PilotCaller(scope=scope, engine=db.get_engine())
    except Exception:
        return None  # Observation setup must never block the existing runner.
