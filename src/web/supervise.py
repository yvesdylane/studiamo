"""/supervise: the exams this person was added to as a supervisor (see
SupervisorService). Each links to the exam's live results page."""

from __future__ import annotations

from flask import Blueprint, g, render_template

from src.web import deps
from src.web.security import login_required

bp = Blueprint("supervise", __name__)


@bp.get("/supervise")
@login_required
def index():
    return render_template("supervise/index.html", exams=deps.supervisors().exams_of(g.user.id))
