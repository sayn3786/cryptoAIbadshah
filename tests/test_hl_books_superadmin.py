"""superadmin profile + one mainnet book per DATA OWNER (Dec 5 2026): who sees
what, the key is encrypted and never returned, users of one data owner share
its book, and nobody reaches another data owner's book."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import hl_books as hb  # noqa: E402


# ── the store's pure parts ───────────────────────────────────────────────────

def test_encryption_needs_the_secret_and_round_trips(monkeypatch):
    monkeypatch.delenv("HL_BOOK_KEY_SECRET", raising=False)
    monkeypatch.delenv("APP_SECRET_KEY", raising=False)
    assert not hb.can_store_keys()
    with pytest.raises(hb.BookError):
        hb.encrypt("0x" + "1" * 64)
    monkeypatch.setenv("HL_BOOK_KEY_SECRET", "a-long-enough-secret")
    tok = hb.encrypt("0x" + "1" * 64)
    assert "1111" not in tok and hb.decrypt(tok) == "0x" + "1" * 64
    monkeypatch.setenv("HL_BOOK_KEY_SECRET", "a-different-secret!!")
    assert hb.decrypt(tok) is None                       # a changed secret cannot read it


def test_key_and_settings_validation():
    from eth_account import Account
    a = Account.create()
    assert hb.agent_address_of(a.key.hex()) == a.address.lower()
    for bad in ("", "0x12", "zz" * 32):
        with pytest.raises(hb.BookError):
            hb.agent_address_of(bad)
    st = hb.clean_settings({"risk_usd": "5", "leverage": "2", "mode": "on"})
    assert st["risk_usd"] == 5.0 and st["leverage"] == 2 and st["mode"] == "on"
    assert hb.effective(st)["daily_loss_usd"] == 15.0          # follows the risk until set
    assert hb.effective({**st, "daily_loss_usd": 7})["daily_loss_usd"] == 7
    for bad in ({"risk_usd": 0}, {"leverage": 50}, {"mode": "max"}, {"risk_usd": "x"}):
        with pytest.raises(hb.BookError):
            hb.clean_settings(bad)


def test_public_never_carries_the_key():
    p = hb.public({"account_address": "0xab", "agent_address": "0xcd", "agent_key_enc": "SECRET",
                   "settings": json.dumps({"risk_usd": 4})})
    assert p["has_key"] is True and "SECRET" not in json.dumps(p) and p["settings"]["risk_usd"] == 4.0


# ── the app: who reaches which book ──────────────────────────────────────────

@pytest.fixture
def app_env(monkeypatch):
    pytest.importorskip("flask")
    import app
    import auth
    import kv
    store = {}
    monkeypatch.setattr(kv, "get_value", lambda k: store.get(k))
    monkeypatch.setattr(kv, "set_value", lambda k, v, ttl_seconds=0: store.__setitem__(k, v) or True)
    monkeypatch.setattr(app, "_scalp_private", lambda *a, **k: None)
    for k in ("CRON_SECRET", "HL_ADMIN_TOKEN", "HL_1D_MAINNET_OWNER", "HL_ALLOW_MAINNET",
              "HYPERLIQUID_1D_MAINNET_ACCOUNT_ADDRESS", "HYPERLIQUID_1D_MAINNET_AGENT_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HL_BOOK_KEY_SECRET", "a-long-enough-secret")
    who = {"u": None}
    monkeypatch.setattr(auth, "current_user", lambda: who["u"])
    rows = {}                                              # keyed by data owner
    monkeypatch.setattr(hb, "get", lambda uid: hb.public(rows.get(uid)))
    monkeypatch.setattr(hb, "key_for", lambda uid: hb.decrypt((rows.get(uid) or {}).get("agent_key_enc")))

    def save(uid, *, account_address=None, agent_key=None, settings=None, taken=None):
        r = rows.setdefault(uid, {})
        if account_address:
            if account_address.lower() in [t.lower() for t in taken or [] if t]:
                raise hb.BookError("that Hyperliquid account is already connected to another book")
            r["account_address"] = account_address.lower()
        if agent_key:
            r["agent_address"] = hb.agent_address_of(agent_key)
            r["agent_key_enc"] = hb.encrypt(agent_key)
        r["settings"] = hb.clean_settings(settings or {}, r.get("settings"))
        return hb.public(r)
    monkeypatch.setattr(hb, "save", save)
    return app, app.app.test_client(), who, rows, store


SUPER_A = {"id": "aaaaaaaa-0000-0000-0000-000000000001", "username": "alice", "role": "superadmin",
           "data_owner": "alice-co"}
SUPER_A2 = {"id": "aaaaaaaa-0000-0000-0000-000000000009", "username": "alice2", "role": "superadmin",
            "data_owner": "alice-co"}                    # same data owner as alice
SUPER_B = {"id": "bbbbbbbb-0000-0000-0000-000000000002", "username": "bob", "role": "superadmin",
           "data_owner": "bob"}
SUPER_NONE = {"id": "dddddddd-0000-0000-0000-000000000004", "username": "dan", "role": "superadmin",
              "data_owner": None}
ADMIN = {"id": "cccccccc-0000-0000-0000-000000000003", "username": "op", "role": "admin"}


def test_superadmin_sees_both_admin_only_testnet(app_env):
    app, c, who, rows, _ = app_env
    who["u"] = ADMIN
    assert c.get("/api/hl/1d?net=mainnet").status_code == 403
    assert c.get("/api/hl/1d?net=testnet").status_code == 200
    who["u"] = SUPER_A
    assert c.get("/api/hl/1d?net=mainnet").status_code == 200
    assert c.get("/api/hl/1d?net=testnet").status_code == 200        # superadmin = admin + mainnet
    who["u"] = {"id": "x", "username": "u", "role": "user"}
    assert c.get("/api/hl/1d?net=mainnet").status_code == 403
    who["u"] = None
    assert c.get("/api/hl/1d?net=mainnet").status_code == 401


def test_each_superadmin_has_their_own_book_and_key(app_env):
    from eth_account import Account
    app, c, who, rows, store = app_env
    who["u"] = SUPER_A
    j = c.get("/api/hl/1d?net=mainnet").get_json()
    assert j["source"] == "dashboard" and not j["gate"]["ok"] and j["paused"] is True
    assert "connect your Hyperliquid account below" in j["gate"]["reasons"]
    k = Account.create()
    acct = "0x" + "a1" * 20
    r = c.post("/api/hl/1d/account", json={"account_address": acct, "agent_key": k.key.hex(),
                                            "settings": {"risk_usd": 5, "mode": "test"}}).get_json()
    assert r["ok"] and r["connection"]["has_key"] and k.key.hex()[2:12] not in json.dumps(r)
    assert k.key.hex() not in json.dumps(rows)                      # stored encrypted only
    j = c.get("/api/hl/1d?net=mainnet").get_json()
    assert j["connection"]["account_address"] == acct and j["config"]["risk_usd"] == 5.0
    assert j["config"]["daily_loss_usd"] == 15.0
    # B sees an empty book of their own - never A's
    who["u"] = SUPER_B
    jb = c.get("/api/hl/1d?net=mainnet").get_json()
    assert jb["connection"]["account_address"] is None and jb["account"] is None
    # B turning trading ON touches only B's data owner's switch
    c.post("/api/hl/1d/pause", json={"net": "mainnet", "paused": False})
    assert store.get(f"hl1d:book:o:bob:{app._deploy_env()}:paused") == "0"
    assert f"hl1d:book:o:alice-co:{app._deploy_env()}:paused" not in store
    # a second login mapped to the SAME data owner sees alice's book
    who["u"] = SUPER_A2
    j2 = c.get("/api/hl/1d?net=mainnet").get_json()
    assert j2["connection"]["account_address"] == acct and j2["config"]["risk_usd"] == 5.0


def test_an_unmapped_superadmin_sees_no_book(app_env):
    app, c, who, rows, _ = app_env
    who["u"] = SUPER_NONE
    r = c.get("/api/hl/1d?net=mainnet")
    assert r.status_code == 409 and "data owner" in r.get_json()["error"]
    assert c.post("/api/hl/1d/account", json={"account_address": "0x" + "11" * 20}).status_code == 409
    assert c.post("/api/hl/1d/pause", json={"net": "mainnet", "paused": False}).status_code == 409


def test_owner_data_owner_gets_the_vercel_book_and_cannot_be_reused(app_env, monkeypatch):
    app, c, who, rows, _ = app_env
    monkeypatch.setenv("HL_1D_MAINNET_OWNER", "Alice-Co")
    monkeypatch.setenv("HYPERLIQUID_1D_MAINNET_ACCOUNT_ADDRESS", "0x" + "ee" * 20)
    who["u"] = SUPER_A
    j = c.get("/api/hl/1d?net=mainnet").get_json()
    assert j["source"] == "vercel" and "connection" not in j
    assert c.post("/api/hl/1d/account", json={"account_address": "0x" + "11" * 20}).status_code == 409
    who["u"] = SUPER_B                                               # nobody else may connect that account
    r = c.post("/api/hl/1d/account", json={"account_address": "0x" + "ee" * 20})
    assert r.status_code == 400 and "already connected" in r.get_json()["error"]


def test_own_wallet_key_and_admin_are_refused(app_env):
    app, c, who, rows, _ = app_env
    who["u"] = ADMIN
    assert c.post("/api/hl/1d/account", json={"account_address": "0x" + "11" * 20}).status_code == 403
    who["u"] = SUPER_A
    r = c.post("/api/hl/1d/account", json={"agent_key": "nope"})
    assert r.status_code == 400 and "private key" in r.get_json()["error"]


def test_server_token_reads_only_the_owner_book(app_env, monkeypatch):
    app, c, who, rows, _ = app_env
    monkeypatch.setenv("CRON_SECRET", "s3cret")
    j = c.get("/api/hl/1d?net=mainnet", headers={"x-cron-secret": "s3cret"}).get_json()
    assert j["source"] == "vercel"


def test_user_books_pass_runs_each_book_on_its_own_account(app_env, monkeypatch):
    from eth_account import Account
    app, c, who, rows, store = app_env
    import hl_1d
    seen = []
    k1, k2 = Account.create(), Account.create()
    monkeypatch.setattr(hb, "active_books", lambda: [
        {"data_owner": "alice-co", "account_address": "0x" + "a1" * 20,
         "agent_key": k1.key.hex(), "settings": hb.effective({"risk_usd": 5})},
        {"data_owner": "bob", "account_address": "0x" + "b2" * 20,
         "agent_key": k2.key.hex(), "settings": hb.effective({"risk_usd": 8, "mode": "on"})},
        {"data_owner": "me", "account_address": "0x" + "c3" * 20,       # the Vercel book's data owner
         "agent_key": k2.key.hex(), "settings": hb.effective({})}])
    monkeypatch.setenv("HL_1D_MAINNET_OWNER", "me")
    monkeypatch.setattr(app, "_hl_1d_pass", lambda now_ms=None, net=None, spec=None:
                        seen.append(spec) or {"ran": False, "reasons": spec["gate"]["reasons"]})
    assert app._hl_user_books_pass() == []                          # nothing while HL_ALLOW_MAINNET is off
    monkeypatch.setenv("HL_ALLOW_MAINNET", "1")
    out = app._hl_user_books_pass()
    assert [s["address"] for s in seen] == ["0x" + "a1" * 20, "0x" + "b2" * 20]   # "me" runs via Vercel
    assert seen[0]["key"] == k1.key.hex() and seen[1]["key"] == k2.key.hex()
    assert seen[0]["conf"]["risk_usd"] == 5.0 and seen[1]["gate"]["mode"] == "on"
    assert seen[0]["kv"] != seen[1]["kv"] and seen[0]["tag"] != seen[1]["tag"] and not seen[0]["alerts"]
    assert all("key" not in json.dumps(o) or "agent" not in json.dumps(o) for o in out)
    assert k1.key.hex() not in json.dumps(out)


def test_data_owner_is_set_by_the_account_manager_only(app_env, monkeypatch):
    app, c, who, rows, _ = app_env
    import user_store
    got = {}
    monkeypatch.setattr(user_store, "set_data_owner",
                        lambda uid, v: got.update(uid=uid, v=v) or {"id": uid, "data_owner": v})
    uid = "eeeeeeee-0000-0000-0000-000000000005"
    who["u"] = SUPER_A                                          # a superadmin cannot remap itself
    assert c.post(f"/api/auth/users/{uid}/data-owner", json={"data_owner": "bob"}).status_code == 403
    who["u"] = {"id": "x", "username": "mgr", "role": "user_admin"}
    r = c.post(f"/api/auth/users/{uid}/data-owner", json={"data_owner": "bob"})
    assert r.status_code == 200 and got == {"uid": uid, "v": "bob"}
    assert c.post(f"/api/auth/users/{uid}/data-owner", json={"data_owner": 5}).status_code == 400


def test_data_owner_validation():
    import user_store
    for ok in ("santosh", "team-1", "a_b"):
        assert user_store.DATA_OWNER.match(ok)
    for bad in ("", "-x", "Upper", "a b", "x" * 33):
        assert not user_store.DATA_OWNER.match(bad)


def test_roles_and_migration():
    import user_store
    assert "superadmin" in user_store.VALID_ROLES
    root = os.path.join(os.path.dirname(__file__), "..")
    sql = open(os.path.join(root, "database", "migrations", "028_superadmin_and_hl_books.sql")).read()
    assert "'superadmin'" in sql and "CREATE TABLE IF NOT EXISTS hl_books" in sql
    assert "ADD COLUMN IF NOT EXISTS data_owner" in sql and "data_owner       text PRIMARY KEY" in sql
    assert "agent_key_enc" in sql and "hl_books_account_unique" in sql
    js = open(os.path.join(root, "dashboard", "js", "mainnet.js")).read()
    assert "/api/hl/1d/account" in js and 'u.role === "superadmin" ? ["mainnet", "testnet"] : ["testnet"]' in js


def test_create_user_needs_a_valid_data_owner_for_superadmin():
    import user_store as us
    with pytest.raises(us.UserValidationError, match="needs a data owner"):
        us.create_user("newsuper", "longenough1", role="superadmin")
    with pytest.raises(us.UserValidationError, match="data owner must be"):
        us.create_user("newsuper", "longenough1", role="superadmin", data_owner="Bad Owner!")


def test_add_user_api_passes_the_data_owner(app_env, monkeypatch):
    app, c, who, rows, _ = app_env
    import user_store
    got = {}
    monkeypatch.setattr(user_store, "create_user", lambda u, p, role="user", data_owner=None:
                        got.update(u=u, role=role, d=data_owner) or {"id": "1", "username": u, "role": role,
                                                                      "data_owner": data_owner})
    who["u"] = {"id": "x", "username": "mgr", "role": "user_admin"}
    r = c.post("/api/auth/users", json={"username": "ravi", "password": "longenough1",
                                         "role": "superadmin", "data_owner": "ravi"})
    assert r.status_code == 200 and got == {"u": "ravi", "role": "superadmin", "d": "ravi"}
    assert c.post("/api/auth/users", json={"username": "x", "password": "longenough1",
                                            "data_owner": 7}).status_code == 400


def test_users_panel_has_the_data_owner_field():
    root = os.path.join(os.path.dirname(__file__), "..", "dashboard")
    html = open(os.path.join(root, "index.html")).read()
    assert 'id="cm-nd"' in html and "body.data_owner = dOwner" in html
    assert "A superadmin needs a data owner ID." in html and "/data-owner" in html


def test_the_app_secret_is_enough_to_store_keys(monkeypatch):
    monkeypatch.delenv("HL_BOOK_KEY_SECRET", raising=False)
    monkeypatch.setenv("APP_SECRET_KEY", "the-apps-session-secret-123")
    tok = hb.encrypt("0x" + "2" * 64)
    assert hb.decrypt(tok) == "0x" + "2" * 64
    monkeypatch.setenv("HL_BOOK_KEY_SECRET", "an-explicit-book-secret")     # an explicit one wins
    assert hb.decrypt(tok) is None


def test_owner_comes_from_vercel_or_the_ui(monkeypatch):
    monkeypatch.setattr(hb, "_setting", lambda k: "santosh" if k == "mainnet_owner" else None)
    hb._OWNER_CACHE.update(v=None, t=0.0)
    monkeypatch.delenv("HL_1D_MAINNET_OWNER", raising=False)
    assert hb.owner_id() == "santosh" and hb.owner_source() == "app"
    monkeypatch.setenv("HL_1D_MAINNET_OWNER", "Ravi")
    assert hb.owner_id() == "ravi" and hb.owner_source() == "vercel"
    hb._OWNER_CACHE.update(v=None, t=0.0)
    with pytest.raises(hb.BookError):
        hb.set_owner("Bad Owner")


def test_setup_is_for_the_account_manager_only(app_env, monkeypatch):
    app, c, who, rows, _ = app_env
    ran = []
    monkeypatch.setattr(hb, "apply_setup", lambda: ran.append(1) or {"ready": True, "owner": None})
    monkeypatch.setattr(hb, "setup_status", lambda: {"ready": False, "owner": None})
    monkeypatch.setattr(hb, "set_owner", lambda v: ran.append(v) or v)
    for u in (SUPER_A, ADMIN, None):
        who["u"] = u
        assert c.post("/api/auth/setup/mainnet-books").status_code == 403
        assert c.get("/api/auth/setup").status_code == 403
        assert c.post("/api/auth/setup/mainnet-owner", json={"data_owner": "x"}).status_code == 403
    assert ran == []
    who["u"] = {"id": "x", "username": "mgr", "role": "user_admin"}
    assert c.get("/api/auth/setup").get_json()["ready"] is False
    assert c.post("/api/auth/setup/mainnet-books").get_json()["ok"] and ran == [1]
    assert c.post("/api/auth/setup/mainnet-owner", json={"data_owner": "santosh"}).get_json()["ok"]
    assert ran == [1, "santosh"]


def test_setup_migration_is_rerunnable_and_shipped():
    root = os.path.join(os.path.dirname(__file__), "..")
    sql = open(hb.MIGRATION).read()
    import re
    creates = re.findall(r"CREATE (?:UNIQUE )?(?:TABLE|INDEX) (\w+ )*", sql)
    assert creates and all("IF NOT EXISTS" in line for line in sql.splitlines() if line.startswith("CREATE"))
    assert "ADD COLUMN IF NOT EXISTS" in sql and "DROP CONSTRAINT IF EXISTS" in sql
    assert "ON CONFLICT (version) DO NOTHING" in sql and "app_settings" in sql
    vj = json.load(open(os.path.join(root, "vercel.json")))
    assert vj["functions"]["api/index.py"]["includeFiles"] == "database/migrations/**"
    html = open(os.path.join(root, "dashboard", "index.html")).read()
    assert "/api/auth/setup/mainnet-books" in html and "/api/auth/setup/mainnet-owner" in html


def test_users_panel_is_search_list_and_one_editor():
    root = os.path.join(os.path.dirname(__file__), "..", "dashboard")
    html = open(os.path.join(root, "index.html")).read()
    for k in ('id="cm-search"', 'id="cm-editor"', 'id="cm-u-add"', 'id="cm-ed-delete"', 'id="cm-ns"',
              "function renderUsers", "function openEditor", "cm-edit"):
        assert k in html
    # the edit applies a data owner BEFORE switching to superadmin, and clears it only after
    i_owner = html.index('if (ownerChanged && dOwner) steps.push')
    i_role = html.index('if (roleChanged) steps.push')
    i_clear = html.index('if (ownerChanged && !dOwner) steps.push')
    assert i_owner < i_role < i_clear
    assert 'id="cm-adduser"' not in html                       # the old row of inputs is gone


def test_logout_is_reachable_from_the_users_panel():
    root = os.path.join(os.path.dirname(__file__), "..", "dashboard")
    html = open(os.path.join(root, "index.html")).read()
    assert 'id="cm-u-logout"' in html
    assert 'getElementById("cm-u-logout").addEventListener("click", logOut)' in html
    assert ".catch(function () {})\n      .then(function () { location.reload(); })" in html


def test_superadmin_has_every_admin_power_but_admin_never_the_live_book(app_env, monkeypatch):
    app, c, who, rows, _ = app_env
    import auth
    monkeypatch.setattr(auth, "enforcement_enabled", lambda: True)
    who["u"] = SUPER_A
    assert auth.is_admin() and app._hl_admin_ok()
    assert app._enforce_dashboard_auth.__call__ is not None
    with app.app.test_request_context("/api/hl/scalp"):
        assert app._enforce_dashboard_auth() is None                   # trades surfaces open to superadmin
    who["u"] = ADMIN
    with app.app.test_request_context("/api/hl/scalp"):
        assert app._enforce_dashboard_auth() is None
    assert c.get("/api/hl/1d?net=mainnet").status_code == 403          # but never the live book
    who["u"] = {"id": "x", "username": "u", "role": "user"}
    with app.app.test_request_context("/api/hl/scalp"):
        assert app._enforce_dashboard_auth()[1] == 403
    assert not auth.is_admin()
