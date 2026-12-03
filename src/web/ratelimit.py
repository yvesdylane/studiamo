"""Rate limiting: how many requests one client may send in a time window.

Counts are kept in Postgres (table rate_limits, one row per bucket and window),
so every worker process and server shares them. A request over a limit gets
429 Too Many Requests with Retry-After.

A whole class often sits behind one internet address (campus wifi), so the
per-address limits are generous; the tight limits are per address *and*
email (logging in, joining an exam, sending emails), per account, and per
exam attempt.

    RATE_LIMITS=0     off (tests, local work)
    RATE_LIMITS=1     the limits below (default)
    RATE_LIMITS=2     every limit doubled (any positive number scales them)

If the database cannot be reached the request goes through (fail open).
"""

from __future__ import annotations

import logging
import os
import random
import time

import sqlalchemy as sa
from flask import Flask, current_app, g, jsonify, render_template, request, session

log = logging.getLogger(__name__)

MINUTE, TEN_MINUTES = 60, 600

# logging in, registering, joining with a code, asking for emails
SENSITIVE = {"auth.login", "auth.register", "verify.resend", "join.join", "join.resend", "join.start"}
# what an open exam page sends by itself (saving, time left, events, camera)
EXAM_PAGE = {"tests.exam_save", "tests.exam_live", "tests.exam_event", "tests.exam_av",
             "join.guest_save", "join.guest_live", "join.guest_event", "join.guest_av"}
SKIP = {"static", "health", None}


def client_ip() -> str:
    """The client's address (the real one behind the proxy when TRUST_PROXY=1)."""
    return request.remote_addr or "?"


def buckets() -> list[tuple[str, int, int]]:
    """(bucket, limit, window seconds) that this request counts against."""
    endpoint, ip = request.endpoint, client_ip()
    user = g.get("user")
    out: list[tuple[str, int, int]] = []
    if endpoint in SENSITIVE and request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()[:120]
        out.append((f"s:ip:{ip}", 400, TEN_MINUTES))           # a whole class joining at once fits
        if email:
            out.append((f"s:ip-email:{ip}:{email}", 10, TEN_MINUTES))
            out.append((f"s:email:{email}", 30, TEN_MINUTES))   # the same account from many addresses
        elif user is None:
            out.append((f"s:ip-anon:{ip}", 60, TEN_MINUTES))
    if endpoint in EXAM_PAGE:
        guest = session.get("join_guest")    # join.GUEST_KEY: a verified guest in this browser
        guest_id = guest.get("guest_id") if isinstance(guest, dict) else None
        who = f"u{user.id}" if user is not None else (f"g{guest_id}" if guest_id else f"ip{ip}")
        attempt = (request.view_args or {}).get("attempt_id")
        out.append((f"e:{who}:{attempt}", 150, MINUTE))
        return out
    if user is not None:
        out.append((f"u:{user.id}", 300, MINUTE))
    else:
        out.append((f"ip:{ip}", 1500, MINUTE))
    return out


def _scale() -> float:
    try:
        return float(current_app.config.get("RATE_LIMITS", 1))
    except (TypeError, ValueError):
        return 1.0


def check():
    """before_request: count the request, and refuse it when a limit is passed."""
    scale = _scale()
    if scale <= 0 or request.endpoint in SKIP:
        return None
    rows = buckets()
    if not rows:
        return None
    now = int(time.time())
    params, values = {}, []
    for i, (bucket, _limit, window) in enumerate(rows):
        params[f"b{i}"], params[f"w{i}"] = bucket[:200], now - now % window
        values.append(f"(:b{i}, to_timestamp(:w{i}), 1)")
    try:
        from src.web import deps

        with deps.db().session() as s:
            hits = dict(s.execute(sa.text(
                "insert into rate_limits (bucket, window_start, hits) values " + ", ".join(values) +
                " on conflict (bucket, window_start) do update set hits = rate_limits.hits + 1"
                " returning bucket, hits"), params).all())
            if random.random() < 0.002:
                s.execute(sa.text("delete from rate_limits where window_start < now() - interval '1 day'"))
    except Exception:  # noqa: BLE001  never let the limiter take the site down
        log.warning("rate limiter unavailable", exc_info=True)
        return None
    for bucket, limit, window in rows:
        if hits.get(bucket[:200], 0) > limit * scale:
            retry = window - now % window
            log.info("rate limited %s on %s", bucket, request.endpoint)
            return too_many(retry)
    return None


def too_many(retry: int):
    from flask_babel import gettext as _

    message = _("Too many requests. Wait %(seconds)s seconds and try again.", seconds=retry)
    wants_json = request.endpoint in EXAM_PAGE or request.accept_mimetypes.best == "application/json" \
        or request.args.get("stamp") or request.headers.get("X-CSRF-Token")
    if wants_json:
        response = jsonify(error=message, retry_after=retry)
    else:
        response = current_app.make_response(render_template("errors/429.html", message=message))
    response.status_code = 429
    response.headers["Retry-After"] = str(retry)
    return response


def init_app(app: Flask) -> None:
    raw = os.getenv("RATE_LIMITS", "1").strip().lower()
    app.config["RATE_LIMITS"] = 0 if raw in ("0", "off", "false", "no") else (float(raw) if _number(raw) else 1)
    app.before_request(check)


def _number(raw: str) -> bool:
    try:
        float(raw)
    except ValueError:
        return False
    return True
