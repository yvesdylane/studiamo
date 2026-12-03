"""Rate limiting (src/web/ratelimit.py): too many logins for one email, too many
requests from one address, and an open exam page, each get 429.

    uv run python -m tests.test_rate_limit

Runs against the real database in .env. Uses test addresses (198.51.100.x)
whose counters are deleted at the end.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
import uuid

import sqlalchemy as sa

from tests.harness import Checks
from tests.test_web_auth import token


def main() -> int:
    os.environ["MARKDOWN_DIR"] = tempfile.mkdtemp(prefix="studiamo-md-")
    from src.app import create_app

    app = create_app()
    db = app.extensions["db"]
    t = Checks()
    run = uuid.uuid4().hex[:6]

    def not_near_window_end(window):     # counts restart each window: don't straddle one
        while time.time() % window > window - 5:
            time.sleep(0.5)

    def client(ip):
        c = app.test_client()
        c.environ_base["REMOTE_ADDR"] = ip
        return c

    try:
        t.section("off")
        app.config["RATE_LIMITS"] = 0
        c = client("198.51.100.1")
        t.check("RATE_LIMITS=0: nothing is counted", all(c.get("/login").status_code == 200 for _ in range(5))
                and not db.fetch_all("select 1 from rate_limits where bucket like '%198.51.100.1%'"))

        t.section("logging in")
        app.config["RATE_LIMITS"] = 1
        not_near_window_end(600)
        c = client("198.51.100.2")
        tok = token(c, "/login")
        email = f"nobody-{run}@example.com"
        codes = [c.post("/login", data={"csrf_token": tok, "email": email, "password": "wrong"}).status_code for _ in range(11)]
        t.check("10 tries for one email from one address, then 429", 429 not in codes[:10] and codes[10] == 429, codes)
        r = c.post("/login", data={"csrf_token": tok, "email": email, "password": "wrong"})
        t.check("429 says when to try again", r.status_code == 429 and 0 < int(r.headers["Retry-After"]) <= 600
                and "Too many requests" in r.get_data(as_text=True))
        r = c.post("/login", data={"csrf_token": tok, "email": f"other-{run}@example.com", "password": "wrong"})
        t.check("another email from the same address (a classmate) still works", r.status_code != 429)
        r = client("198.51.100.3").post("/login", data={"csrf_token": tok, "email": email, "password": "wrong"})
        t.check("the same email from another address: its own count", r.status_code != 429)

        t.section("everything else, per address")
        app.config["RATE_LIMITS"] = 0.01          # 15 a minute for an address, to test quickly
        not_near_window_end(60)
        c = client("198.51.100.4")
        codes = [c.get("/login").status_code for _ in range(16)]
        t.check("over the per-address limit -> 429", codes[:15].count(200) == 15 and codes[15] == 429, codes)
        t.check("static files are not counted", c.get("/static/css/app.css").status_code == 200)
        t.check("another address is not affected", client("198.51.100.5").get("/login").status_code == 200)
        r = c.get("/login", headers={"Accept": "application/json"})
        t.check("JSON callers get JSON", r.status_code == 429 and r.get_json()["retry_after"] > 0)
    finally:
        app.config["RATE_LIMITS"] = 0
        db.execute(sa.text("delete from rate_limits where bucket like '%198.51.100.%' or bucket like :e"), {"e": f"%-{run}@example.com"})
    return t.summary()


if __name__ == "__main__":
    sys.exit(main())
