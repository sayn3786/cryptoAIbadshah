"""
Recover account management: create a NEW user_admin (account manager) login
with a random strong password, when no one can sign in as one (Dec 5 2026).

Uses the app's bootstrap path (POST /api/auth/users with CRON_SECRET, which
may only CREATE accounts). Tries manager2, manager3, ... until a name is
free. The username and password go to the owner's PRIVATE Telegram only;
the public log prints nothing but whether it worked.

    python -m create_manager --telegram
"""
from __future__ import annotations

import os
import secrets
import sys


def create(app_url: str, secret: str, *, post=None, tries: int = 8):
    """(username, password) of the created account, or (None, reason)."""
    import requests
    post = post or (lambda url, **kw: requests.post(url, **kw))
    for n in range(2, 2 + tries):
        user = f"manager{n}"
        pw = secrets.token_urlsafe(15)                   # ~20 chars, URL-safe
        r = post(f"{app_url.rstrip('/')}/api/auth/users", headers={"x-cron-secret": secret},
                 json={"username": user, "password": pw, "role": "user_admin"}, timeout=30)
        try:
            j = r.json()
        except ValueError:
            j = {}
        if r.status_code == 200 and j.get("ok"):
            return user, pw
        if "already exists" in str(j.get("error") or ""):
            continue
        return None, f"HTTP {r.status_code} {str(j.get('error_code') or '')}".strip()
    return None, "no free managerN name"


def send_owner_only(text: str, *, post=None) -> bool:
    """To TELEGRAM_REPORT_CHAT_ID ONLY - never the extra / mirror chats that
    weekly_report.send_private also copies to (a password must reach the owner
    alone)."""
    import requests
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN", ""), os.getenv("TELEGRAM_REPORT_CHAT_ID", "")
    if not token or not chat:
        return False
    post = post or requests.post
    r = post(f"https://api.telegram.org/bot{token}/sendMessage",
             json={"chat_id": chat, "text": text, "disable_web_page_preview": True}, timeout=20)
    return getattr(r, "status_code", 0) == 200


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="create_manager", description=__doc__.split("\n\n")[0])
    ap.add_argument("--telegram", action="store_true", required=True)
    ap.parse_args(argv)
    app_url, secret = os.getenv("APP_URL", ""), os.getenv("CRON_SECRET", "")
    if not app_url or not secret:
        print("error: APP_URL and CRON_SECRET are needed", file=sys.stderr)
        return 2
    try:
        user, pw = create(app_url, secret)
    except Exception as exc:                             # noqa: BLE001
        print(f"error: {type(exc).__name__}", file=sys.stderr)
        return 2
    if user is None:
        print(f"not created: {pw}")                      # pw holds the reason here, never a password
        return 1
    text = (f"🔑 New account manager (user_admin) login\n"
            f"username: {user}\npassword: {pw}\n\n"
            f"Sign in at the dashboard → Users → Reset pw on manager1 (or keep this one). "
            f"Then change this password (or delete {user}) - and delete this message.")
    try:
        sent = send_owner_only(text)
    except Exception as exc:                             # noqa: BLE001
        sent = False          # never print it: the URL carries the bot token
        print(f"telegram error: {type(exc).__name__}")
    print(f"created: yes; telegram: {'sent' if sent else 'NOT sent'}")
    return 0 if sent else 1


if __name__ == "__main__":
    sys.exit(main())
