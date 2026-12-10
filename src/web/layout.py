"""The page frame of the redesign (issue #30): which area a page belongs to
(learn, studio, admin or none), its side menu, and whether it uses the game
look (outlined cards with a hard shadow) or the calm one.

base.html reads `layout()` once per page."""

from __future__ import annotations

from flask import Flask, g, request, url_for
from flask_babel import lazy_gettext as _l

# pages that keep the game look: the player's own pages
GAME_ENDPOINTS = {"pages.home", "learn.dashboard", "learn.leaderboard", "account.profile", "tests.result"}

# pages with no side menu even when logged in (sitting an exam needs the whole screen)
NO_SIDE = {"tests.take_exam", "tests.take_exercise", "join.guest_attempt", "learn.note"}

AREA_OF_BLUEPRINT = {
    "learn": "learn", "tests": "learn", "account": "learn",
    "studio": "studio", "studio_tests": "studio", "supervise": "studio",
    "admin": "admin", "admin_catalog": "admin",
}


def _area() -> str | None:
    ep = request.endpoint or ""
    if ep == "pages.home" and g.get("user") is not None:
        return "learn"                               # logged in, the home page is the lobby
    if ep == "entry_check.waiting_room":
        return "studio"
    return AREA_OF_BLUEPRINT.get(request.blueprint or "")


def _learn_items(ep: str) -> list[dict]:
    user = g.get("user")
    items = [
        ("home", _l("Lobby"), url_for("learn.dashboard"), ep in ("learn.dashboard", "pages.home")),
        ("book", _l("Courses"), url_for("learn.courses"), ep in ("learn.courses", "learn.course", "learn.note")),
        ("pen", _l("Exercises"), url_for("learn.exercises"), ep in ("learn.exercises", "tests.exercise", "tests.take_exercise")),
        ("clock", _l("Exams"), url_for("learn.exams"), ep in ("learn.exams", "tests.exam", "tests.take_exam", "tests.result", "entry_check.student_check")),
        ("trophy", _l("Leaderboard"), url_for("learn.leaderboard"), ep == "learn.leaderboard"),
    ]
    if user is not None:
        own = ep == "account.profile" and (request.view_args or {}).get("user_id") == user.id
        items += [("user", _l("Profile"), url_for("account.profile", user_id=user.id), own),
                  ("gear", _l("Settings"), url_for("account.settings"), ep == "account.settings")]
    return [dict(icon=i, label=lb, href=h, here=here, count=None) for i, lb, h, here in items]


def _studio_items(ep: str) -> list[dict]:
    items = [
        ("grid", _l("Studio home"), url_for("studio.index"), ep in ("studio.index", "studio.course", "studio.edit_note")),
        ("list", _l("Question bank"), url_for("studio_tests.bank_all"), ep in ("studio_tests.bank_all", "studio_tests.bank", "studio_tests.edit_question", "studio_tests.new_question", "studio_tests.new_free_question")),
        ("clock", _l("New exam"), url_for("studio_tests.new_standalone_exam"), ep in ("studio_tests.new_standalone_exam", "studio_tests.new_exam")),
        ("eye", _l("Supervise"), url_for("supervise.index"), ep in ("supervise.index", "entry_check.waiting_room")),
        ("spark", _l("Assistant"), url_for("studio.assistant"), ep == "studio.assistant"),
        ("doc", _l("Writing guide"), url_for("studio.guide"), ep == "studio.guide"),
    ]
    return [dict(icon=i, label=lb, href=h, here=here, count=None) for i, lb, h, here in items]


def _admin_items(ep: str, counts: dict) -> list[dict]:
    items = [
        ("grid", _l("Dashboard"), "admin.index", ep == "admin.index", None),
        ("inbox", _l("Review"), "admin.review_queue", ep in ("admin.review_queue", "admin.review_item"), counts.get("review")),
        ("star", _l("Exam exp"), "admin.exam_exp", ep == "admin.exam_exp", counts.get("exam_exp")),
        ("user", _l("Lecturer requests"), "admin.lecturer_requests", ep == "admin.lecturer_requests", counts.get("lecturers")),
        ("clock", _l("Exams"), "admin.exams", ep == "admin.exams", None),
        ("doc", _l("Notes"), "admin.notes", ep == "admin.notes", None),
        ("users", _l("Users"), "admin.users", ep == "admin.users", None),
        ("globe", _l("Official exams"), "admin_catalog.catalogue", ep in ("admin_catalog.catalogue", "admin_catalog.edit"), None),
        ("list", _l("Questions to review"), "admin_catalog.bank", ep == "admin_catalog.bank", counts.get("bank")),
    ]
    return [dict(icon=i, label=lb, href=url_for(e), here=here, count=n) for i, lb, e, here, n in items]


def _areas(roles) -> list[dict]:
    """The Learn / Studio / Admin switch: only the areas this user may open."""
    out = [dict(key="learn", label=_l("Learn"), href=url_for("learn.dashboard"))]
    if "lecturer" in roles or "admin" in roles:
        out.append(dict(key="studio", label=_l("Studio"), href=url_for("studio.index")))
    if "admin" in roles:
        out.append(dict(key="admin", label=_l("Admin"), href=url_for("admin.index")))
    return out


def _player():
    """The signed-in player's level and rank for the top bar, or None."""
    user = g.get("user")
    if user is None:
        return None
    if "player_level" not in g:
        try:
            from src.web import deps
            g.player_level = deps.players().get_level(user.id)
        except Exception:  # noqa: BLE001  the bar never breaks a page
            g.player_level = None
    return g.player_level


def layout() -> dict:
    ep = request.endpoint or ""
    user = g.get("user")
    roles = g.get("roles", frozenset())
    area = _area() if user is not None else None
    if area == "studio" and not ("lecturer" in roles or "admin" in roles):
        area = "learn"
    if area == "admin" and "admin" not in roles:
        area = None
    side = []
    if area and ep not in NO_SIDE:
        if area == "learn":
            side = _learn_items(ep)
        elif area == "studio":
            side = _studio_items(ep)
        else:
            try:
                from src.web.admin import _counts
                counts = _counts()
            except Exception:  # noqa: BLE001  the menu never breaks a page
                counts = {}
            side = _admin_items(ep, counts)
    return {
        "area": area,
        "areas": _areas(roles) if user is not None else [],
        "side": side,
        "game": ep in GAME_ENDPOINTS,
        "focus": ep in NO_SIDE,
        "player": _player(),
    }


def init_app(app: Flask) -> None:
    app.jinja_env.globals.update(layout=layout)
