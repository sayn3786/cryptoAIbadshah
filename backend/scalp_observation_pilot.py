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
            if self.report is not None:
                try:
                    self.report(dict(status))
                except Exception:
                    pass
