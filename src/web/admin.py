"""Admin pages (admin sessions only, see security.py), one per job, with a
shared menu (partials/admin_menu.html): overview, the review queue (lecturers'
notes, exercises and practice exams), exams waiting for their exp, lecturer
requests and users. Official exams and the bank are in admin_catalog.py.

Admins never appear in the database as admins. From here they can approve or
reject lecturer requests and give or take the lecturer role.
"""

from __future__ import annotations

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for
from flask_babel import gettext as _

from src.progress.service.ExpRules import DEFAULT_EXP
from src.user.dto.UserDto import UserRolesUpdate
from src.user.models.LecturerApplication import LecturerApplicationStatus
from src.user.models.User import UserRole
from src.user.service.LecturerApplicationErrors import LecturerApplicationNotFoundError, LecturerApplicationReviewedError
from src.user.service.UserErrors import UserNotFoundError
from src.web import deps
from src.web.paging import paged, paged_list
from src.web.security import admin_required

bp = Blueprint("admin", __name__, url_prefix="/admin")


@bp.before_request
@admin_required
def _only_admins():
    return None


def _counts() -> dict:
    """How much waits in each section: the admin menu shows it."""
    return {"review": len(deps.review().pending()), "exam_exp": len(deps.progress().exams_awaiting_exp()),
            "lecturers": len(deps.lecturer_apps().list(status=LecturerApplicationStatus.PENDING, limit=100)),
            "bank": len(deps.catalog().pending_questions())}


@bp.app_context_processor
def _admin_menu():
    """admin_counts for the admin menu (partials/admin_menu.html), on admin pages only."""
    if request.blueprint not in ("admin", "admin_catalog"):
        return {}
    try:
        return {"admin_counts": _counts()}
    except Exception:  # noqa: BLE001  the menu never breaks a page
        return {"admin_counts": {}}


@bp.get("/")
def index():
    """Overview: what is waiting, with a link to each section."""
    return render_template("admin/index.html", user_count=deps.users().count(), course_count=deps.courses().count())


@bp.get("/review")
def review_queue():
    return render_template("admin/review_queue.html", page=paged_list(deps.review().pending(), per_page=25))


@bp.get("/exam-exp")
def exam_exp():
    return render_template("admin/exam_exp.html", page=paged_list(deps.progress().exams_awaiting_exp(), per_page=25),
                           default_exam_exp={"scheduled": DEFAULT_EXP["scheduled_exam"], "system": DEFAULT_EXP["system_exam"]})


@bp.get("/lecturers")
def lecturer_requests():
    page = paged_list(deps.lecturer_apps().list(status=LecturerApplicationStatus.PENDING, limit=100), per_page=25)
    return render_template("admin/lecturers.html", page=page, people={a.user_id: deps.users().get(a.user_id) for a in page.items})


def _lists():
    from src.admin.AdminListService import AdminListService

    return AdminListService(deps.db())


@bp.get("/exams")
def exams():
    """Every exam on Studiamo: search, filters, pages; edit or open its results."""
    from src.admin.AdminListService import EXAM_STATES

    f = {"search": request.args.get("q", "").strip(),
         "state": request.args.get("state") if request.args.get("state") in EXAM_STATES else None,
         "kind": request.args.get("kind") if request.args.get("kind") in ("scheduled", "system") else None,
         "published": request.args.get("published") if request.args.get("published") in ("yes", "no") else None}
    page = paged(lambda limit, offset: _lists().exams(**f, limit=limit, offset=offset), lambda: _lists().count_exams(**f), per_page=25)
    return render_template("admin/exams.html", page=page, f=f, filtered=any(f.values()))


@bp.get("/notes")
def notes():
    """Every note on Studiamo: search, filters, pages; edit or read it."""
    from src.admin.AdminListService import REVIEW_STATES

    course = request.args.get("course", "")
    f = {"search": request.args.get("q", "").strip(),
         "status": request.args.get("status") if request.args.get("status") in REVIEW_STATES else None,
         "course_id": int(course) if course.isdigit() else None}
    page = paged(lambda limit, offset: _lists().notes(**f, limit=limit, offset=offset), lambda: _lists().count_notes(**f), per_page=25)
    return render_template("admin/notes.html", page=page, f=f, filtered=any(v is not None and v != "" for v in f.values()),
                           courses=_lists().courses())


@bp.get("/users")
def users():
    query = request.args.get("q", "").strip()
    if query:
        page = paged(lambda limit, offset: deps.users().search(query, limit=limit, offset=offset),
                     lambda: deps.users().count_search(query), per_page=50)
    else:
        page = paged(lambda limit, offset: deps.users().list(limit=limit, offset=offset), deps.users().count, per_page=50)
    return render_template("admin/users.html", page=page, query=query)


@bp.post("/exams/<int:exam_id>/exp")
def set_exam_exp(exam_id: int):
    """Set an exam's exp; students who already took it receive theirs now."""
    from src.base.ServiceErrors import ServiceError

    try:
        paid = deps.progress().set_exam_exp(exam_id, int(request.form.get("max_exp") or 0))
    except ValueError:
        flash(_("Exp must be a whole number of 0 or more."))
    except ServiceError:
        abort(404)
    else:
        flash(_("Exp set. The exp of %(n)s student(s) who took the exam was updated.", n=paid))
    return redirect(request.referrer if (request.referrer or "").startswith(request.host_url) else url_for("admin.exam_exp"))


# ------------------------------------------------------------------ review
@bp.route("/review/<kind>/<int:item_id>", methods=["GET", "POST"])
def review_item(kind: str, item_id: int):
    from src.base.ServiceErrors import ServiceError
    from src.content.StudiamoMarkdown import render

    if kind not in ("note", "exercise", "exam"):
        abort(404)
    rv = deps.review()
    error = None
    if request.method == "POST":
        decision = request.form.get("decision")
        try:
            exp = int(request.form.get("max_exp") or 0)
            if decision == "approve":
                if kind == "exam":   # set_exam_exp also pays students who already took it
                    rv.approve(kind, item_id, reviewer_id=g.user.id)
                    deps.progress().set_exam_exp(item_id, max(0, exp))
                else:
                    rv.approve(kind, item_id, reviewer_id=g.user.id, max_exp=exp)
                    # anyone who already earned it (an approved item edited again) gets the new value
                    (deps.progress().reprice_note if kind == "note" else deps.progress().reprice_exercise)(item_id)
                flash(_("Approved and published."))
            elif decision == "reject":
                rv.reject(kind, item_id, reviewer_id=g.user.id, comment=request.form.get("comment", ""))
                flash(_("Sent back to the lecturer with your comment."))
            else:
                abort(400)
            return redirect(url_for("admin.review_queue"))
        except ValueError:
            error = _("Exp must be a whole number.")
        except ServiceError as exc:
            error = str(exc)
    try:
        if kind == "note":
            item = deps.notes().get(item_id)
            course = deps.courses().get(deps.topics().get(item.topic_id).course_id)
            try:
                body = render(deps.notes().read_content(item_id))
            except FileNotFoundError:
                body = render("")
            questions = []
        elif kind == "exercise":
            item = deps.exercises().get(item_id)
            course = deps.courses().get(deps.topics().get(item.topic_id).course_id)
            body = None
            questions = deps.questions().get_many([q.question_id for q in sorted(item.questions, key=lambda q: q.position)])
        else:
            item = deps.exams().get(item_id)
            course = deps.courses().get(item.course_id)
            body = None
            with deps.db().session() as session:
                from src.exam.service.ExamService import ExamService

                ids = ExamService.pool_question_ids(session, ExamService.find(session, item_id))
            questions = deps.questions().get_many(ids)
    except ServiceError:
        abort(404)
    rendered = {q.id: (render(q.body_md).html, render(q.explanation_md or "").html) for q in questions}
    return render_template("admin/review.html", kind=kind, item=item, course=course, body=body, questions=questions,
                           rendered=rendered, error=error, default_exp=DEFAULT_EXP)


@bp.post("/applications/<int:application_id>")
def review(application_id: int):
    decision = request.form.get("decision")
    try:
        if decision == "approve":
            deps.lecturer_apps().approve(application_id, reviewer_id=g.user.id)
            flash(_("Approved: the account is now a lecturer."))
        elif decision == "reject":
            deps.lecturer_apps().reject(application_id, reviewer_id=g.user.id)
            flash(_("Request rejected."))
        else:
            abort(400)
    except LecturerApplicationNotFoundError:
        abort(404)
    except LecturerApplicationReviewedError as exc:
        flash(str(exc))
    return redirect(url_for("admin.lecturer_requests"))


@bp.post("/users/<int:user_id>/roles")
def set_roles(user_id: int):
    roles = [UserRole.STUDENT]
    if request.form.get("lecturer") == "on":
        roles.append(UserRole.LECTURER)
    try:
        user = deps.users().set_roles(user_id, UserRolesUpdate(roles=roles))
    except UserNotFoundError:
        abort(404)
    flash(_('%(name)s is now: %(value)s.', name=user.name, value=', '.join(r.value for r in user.roles)))
    return redirect(request.referrer if (request.referrer or "").startswith(request.host_url) else url_for("admin.users"))
