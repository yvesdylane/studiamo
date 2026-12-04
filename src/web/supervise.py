"""/supervise: the exams this person was added to as a supervisor (see
SupervisorService). Each links to the exam's live results page."""

from __future__ import annotations

from flask import Blueprint, g, render_template, request

from src.web import deps
from src.web.security import login_required

bp = Blueprint("supervise", __name__)

# the pages that show the "You supervise" panel on the right
PANEL_PAGES = {"learn.exams", "join.join", "tests.exam", "learn.dashboard", "pages.home"}


@bp.app_context_processor
def _panel():
    """supervise_panel: this person's exams to supervise (coming up, running, just ended)."""
    from datetime import UTC, datetime

    user = g.get("user")
    if user is None or request.endpoint not in PANEL_PAGES:
        return {}
    try:
        items = deps.supervisors().panel(user.id)
    except Exception:  # noqa: BLE001  the panel never breaks a page
        return {}
    return {"supervise_panel": items, "supervise_now": datetime.now(UTC)}


@bp.get("/supervise")
@login_required
def index():
    return render_template("supervise/index.html", exams=deps.supervisors().exams_of(g.user.id))
