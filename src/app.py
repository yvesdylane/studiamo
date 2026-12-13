"""Flask application factory.

    flask --app main run --debug      or      python main.py

On startup the database is migrated to the latest revision (set
AUTO_MIGRATE=0 to skip, e.g. when migrations run in a separate deploy step).
"""

from __future__ import annotations

import logging
import os

from dotenv import load_dotenv
from flask import Flask, current_app, jsonify

import src.models  # noqa: F401  (registers every model before the first query)
from src.db.DB import Db
from src.db.migrate import upgrade_database
from src.player.PlayerStats import PlayerRank

log = logging.getLogger(__name__)


def get_db() -> Db:
    """The app's Db, e.g. `with get_db().session() as s: ...` inside a route."""
    return current_app.extensions["db"]


def _ice_servers() -> list:
    import json

    raw = os.getenv("WEBRTC_ICE_SERVERS", "").strip()
    if raw:
        try:
            servers = json.loads(raw)
            if isinstance(servers, list):
                return servers
        except ValueError:
            pass
        log.warning("WEBRTC_ICE_SERVERS is not a JSON list: using the default STUN servers")
    return [{"urls": ["stun:stun.l.google.com:19302", "stun:stun.cloudflare.com:3478"]}]


def create_app() -> Flask:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s [%(name)s] %(message)s")

    app = Flask(__name__)
    secret = os.getenv("SECRET_KEY")
    if not secret:
        log.warning("SECRET_KEY is not set: using a development key; sessions are not safe")
    app.config["SECRET_KEY"] = secret or "dev-only-change-me"
    # set SESSION_COOKIE_SECURE=1 when the site is served over https
    app.config["SESSION_COOKIE_SECURE"] = os.getenv("SESSION_COOKIE_SECURE", "0") == "1"
    # behind a reverse proxy (nginx, Caddy…) that serves https: trust its X-Forwarded-* headers,
    # so links in emails, the Google callback and the MCP address use https and the real host
    if os.getenv("TRUST_PROXY", "0") == "1":
        from werkzeug.middleware.proxy_fix import ProxyFix

        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    # live camera/microphone during exams (WebRTC): how browsers find a path to each other.
    # STUN is enough on most networks; add a TURN server here for strict mobile/campus networks.
    app.config["ICE_SERVERS"] = _ice_servers()

    db = Db.from_env()
    app.extensions["db"] = db

    if os.getenv("AUTO_MIGRATE", "1") != "0":
        upgrade_database(db)

    from src.web import account, admin, admin_catalog, appearance, auth, charts, entry_check, google, i18n, join, layout, learn, mcp, media, pages, photos, rank_colors, ratelimit, security, studio, studio_tests, supervise, tests, verify

    i18n.init_app(app)
    security.init_app(app)
    ratelimit.init_app(app)        # after security: limits per account need g.user
    appearance.init_app(app)
    charts.init_app(app)
    rank_colors.init_app(app)
    layout.init_app(app)
    app.register_blueprint(pages.bp)
    app.register_blueprint(auth.bp)
    google.init_app(app)
    verify.init_app(app)
    media.init_app(app)
    mcp.init_app(app)
    join.init_app(app)
    for blueprint in (learn.bp, studio.bp, studio_tests.bp, tests.bp, account.bp, admin.bp, admin_catalog.bp, entry_check.bp, supervise.bp, photos.bp):
        app.register_blueprint(blueprint)
    app.jinja_env.globals.update(
        nav_courses=pages.catalog,
        ranks=[r.value for r in PlayerRank],  # F ... S, lowest first
    )

    @app.get("/health")
    def health():
        ok = get_db().ping()
        return jsonify(status="ok" if ok else "db_unreachable"), 200 if ok else 503

    return app
