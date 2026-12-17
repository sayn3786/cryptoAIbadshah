"""Every-minute pass must not read Postgres each minute (Dec 17 2026: Neon's
free 100 CU-hours ran out because the database never scaled to zero)."""
import contextlib
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import hl_books as hb  # noqa: E402


@pytest.fixture
def kvstore(monkeypatch):
    import kv
    store = {}
    monkeypatch.setattr(kv, "get_value", lambda k: store.get(k))
    monkeypatch.setattr(kv, "set_value", lambda k, v, ttl_seconds=0: store.__setitem__(k, v) or True)
    monkeypatch.delenv("HL_1D_MAINNET_OWNER", raising=False)
    hb._OWNER_CACHE.update(v=None, t=0.0)
    return store


def test_slot_turns_just_after_the_hourly_monitor():
    base = 3_600 * 1000                                  # some :00 boundary
    assert hb.db_slot(base + 7 * 60) == hb.db_slot(base - 60)            # :07 still the old slot
    assert hb.db_slot(base + 8 * 60) == hb.db_slot(base - 60) + 1        # :08 new slot
    assert hb.db_slot(base + 38 * 60) == hb.db_slot(base + 8 * 60)       # :38 too (no half-hour refresh)
    assert hb.db_slot(base + 67 * 60) == hb.db_slot(base + 8 * 60)       # until the next :08


def test_owner_read_once_per_slot_and_failures_not_kept(kvstore, monkeypatch):
    calls = []
    monkeypatch.setattr(hb, "_setting", lambda k: calls.append(k) or "santosh")
    assert hb.owner_id() == "santosh"
    hb._OWNER_CACHE.update(v=None, t=0.0)                # a new serverless instance
    assert hb.owner_id() == "santosh" and calls == ["mainnet_owner"]
    kvstore.clear()
    hb._OWNER_CACHE.update(v=None, t=0.0)

    def boom(k):
        raise RuntimeError("db down")
    monkeypatch.setattr(hb, "_setting", boom)
    assert hb.owner_id() == ""
    assert hb._owner_key() not in kvstore                # a failed read is never cached


def test_active_books_skip_the_database_when_no_other_book(kvstore, monkeypatch):
    q = []
    rows = [{"data_owner": "santosh", "account_address": "0xa", "agent_key_enc": "e", "settings": {}}]
    monkeypatch.setattr(hb, "_q", lambda *a, **k: q.append(1) or rows)
    monkeypatch.setattr(hb, "decrypt", lambda x: "key")
    monkeypatch.setattr(hb, "owner_id", lambda: "santosh")
    assert len(hb.active_books()) == 1 and len(q) == 1   # only the owner's book: count 0 kept
    assert hb.active_books() == [] and len(q) == 1       # rest of the slot: no database read
    kvstore[hb._others_key()] = "dirty"                  # a book was saved
    hb.active_books()
    assert len(q) == 2
    rows.append({"data_owner": "friend", "account_address": "0xb", "agent_key_enc": "e", "settings": {}})
    kvstore[hb._others_key()] = "dirty"
    hb.active_books()
    assert hb.active_books()[1]["data_owner"] == "friend" and len(q) == 4   # others: read each pass


def test_tracker_status_cached_per_slot(kvstore, monkeypatch):
    import app
    import signal_store
    calls = []
    monkeypatch.setattr(signal_store, "get_signal",
                        lambda sid: calls.append(sid) or {"status": "open", "entry_price": "1.5"})
    st = app._hl_1d_status_fn()
    assert st("s1") == "OPEN" and st.detail("s1")["entry_price"] == "1.5"
    st2 = app._hl_1d_status_fn()                         # the next minute's pass
    assert st2("s1") == "OPEN" and st2.detail("s1")["entry_price"] == "1.5" and calls == ["s1"]

    def boom(sid):
        raise RuntimeError("db down")
    monkeypatch.setattr(signal_store, "get_signal", boom)
    st3 = app._hl_1d_status_fn()
    assert st3("s2") is None
    import json
    kept = json.loads(next(v for k, v in kvstore.items() if k.startswith("hl1d:sigstatus:")))
    assert "s2" not in kept and "s1" in kept              # a failed read is never cached
    monkeypatch.setattr(signal_store, "get_signal", lambda sid: None)
    st4 = app._hl_1d_status_fn()
    assert st4("s3") is None and app._hl_1d_status_fn()("s3") is None
