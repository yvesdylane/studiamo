"""Studio, part 2: the question bank, exercises and exams, and grading by hand.

Question texts and explanations are Studiamo Markdown, so a question can show
runnable code, a file tree or a live diagram.

Dates in forms are in APP_TIMEZONE (.env, default UTC); stored in UTC.

Review: lecturers never set exp, and their exercises and practice (system)
exams are published by an admin after review (src/review/ReviewService.py).
Their scheduled exams they publish themselves. A lecturer's change to approved
content (or to a question it uses) sends it back to review.
"""

from __future__ import annotations

import os
import re
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from flask import Blueprint, Response, abort, flash, g, jsonify, redirect, render_template, request, url_for
from markupsafe import escape
from flask_babel import gettext as _
from pydantic import ValidationError

from src.attempt.AttemptResultDto import ManualGrade
from src.attempt.service import Grading, TextMarking
from src.attempt.service.AttemptErrors import AttemptNotAwaitingGradingError, AttemptNotFoundError, ManualGradeInvalidError
from src.base.ServiceErrors import NotFoundError, ServiceError
from src.exam.service.SupervisorService import SupervisorAccountNotFoundError, SupervisorIsOwnerError
from src.content.StudiamoMarkdown import render
from src.exam.dto.ExamDto import ExamCreate, ExamUpdate
from src.exam.dto.ExamQuestionDto import ExamQuestionBase
from src.exam.models.Exam import ExamKind
from src.exam.service.ExamService import is_open
from src.catalog.service.CatalogService import SOURCES, fits
from src.exercise.dto.ExerciseDto import ExerciseCreate, ExerciseUpdate
from src.exercise.dto.ExerciseQuestionDto import ExerciseQuestionBase
from src.question.dto.QuestionDto import QuestionCreate, QuestionUpdate
from src.question.dto.QuestionOptionDto import QuestionOptionCreate
from src.question.dto.QuestionTestCaseDto import QuestionTestCaseCreate
from src.question.models.Question import CodeLanguage, QuestionType
from src.question.service.QuestionErrors import QuestionInUseError, QuestionInvalidError, QuestionNotFoundError
from src.web import deps
from src.progress.service.ExpRules import DEFAULT_EXP
from src.web.security import login_required
from src.web.studio import review_action

bp = Blueprint("studio_tests", __name__, url_prefix="/studio")

RUNNABLE = {CodeLanguage.PYTHON, CodeLanguage.JAVASCRIPT}


def tz() -> ZoneInfo:
    return ZoneInfo(os.getenv("APP_TIMEZONE", "UTC"))


def parse_local(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value).replace(tzinfo=tz()).astimezone(UTC)


def to_local(value: datetime | None) -> str:
    return value.astimezone(tz()).strftime("%Y-%m-%dT%H:%M") if value else ""


# what an exam's supervisors may open too (each checks _supervised_exam)
SUPERVISOR_PAGES = {"studio_tests.exam_results", "studio_tests.submit_for_student", "studio_tests.live_request",
                    "studio_tests.live_state", "studio_tests.live_answer", "studio_tests.live_stop"}


@bp.before_request
@login_required
def _only_authors():
    if not deps.can_author() and request.endpoint not in SUPERVISOR_PAGES:
        abort(404)


def _error_text(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        return "; ".join(e["msg"].removeprefix("Value error, ") for e in exc.errors())
    return str(exc)


def _int(name: str, default: int | None = None) -> int | None:
    raw = (request.form.get(name) or "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def _float(name: str, default: float | None = None) -> float | None:
    raw = (request.form.get(name) or "").strip().replace(",", ".")
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


def _course_topics(course_id: int):
    return deps.topics().list_for_course(course_id)


# ============================================================ question bank
@bp.get("/courses/<int:course_id>/questions")
def bank(course_id: int):
    course = deps.require_course_editor(course_id)
    from src.web.paging import paged

    page = paged(lambda limit, offset: deps.questions().list(course_id=course_id, limit=limit, offset=offset),
                 lambda: deps.questions().count(course_id=course_id), per_page=50)
    return render_template("studio/bank.html", course=course, questions=page.items, page=page,
                           topics={t.id: t for t in _course_topics(course_id)})


@bp.get("/questions")
def bank_all():
    """Every question the user wrote (an admin: everyone's), filtered by exam, subject, paper, year…"""
    def arg(name):
        v = request.args.get(name, "")
        return int(v) if v.isdigit() else None
    source = request.args.get("source") if request.args.get("source") in SOURCES else None
    status = request.args.get("status") if request.args.get("status") in ("approved", "pending", "rejected") else None
    qtype = request.args.get("type") if request.args.get("type") in {t.value for t in QuestionType} else None
    catalog = deps.catalog()
    filters = {"exam_id": arg("exam"), "subject_id": arg("subject"), "paper_id": arg("paper"), "exam_year": arg("year"),
               "source": source, "bank_status": status, "type": QuestionType(qtype) if qtype else None}
    from src.web.paging import paged

    author = None if deps.is_admin() else g.user.id
    page = paged(lambda limit, offset: deps.questions().list(author_id=author, limit=limit, offset=offset, **filters),
                 lambda: deps.questions().count(author_id=author, **filters), per_page=50)
    subjects = catalog.subject_choices()
    return render_template("studio/bank_all.html", questions=page.items, page=page, tree=catalog.tree(), subject_groups=catalog.subject_groups(),
                           subject_names={c.id: f"{c.group} · {c.label}" for c in subjects},
                           paper_names={p.id: p.label.split(" · ")[0] for p in catalog.paper_choices()},
                           papers=catalog.paper_choices(), sources=SOURCES, types=list(QuestionType),
                           args=request.args, filtered=any(v is not None for v in filters.values()))


def _question_form() -> dict:
    """The question editor's fields, as entered."""
    labels = request.form.getlist("opt_label")
    correct = set(request.form.getlist("opt_correct"))
    options = [{"label": l.strip(), "is_correct": str(i) in correct} for i, l in enumerate(labels) if l.strip()]
    inputs, expected = request.form.getlist("tc_input"), request.form.getlist("tc_expected")
    weights, hidden = request.form.getlist("tc_weight"), set(request.form.getlist("tc_hidden"))
    cases = []
    for i, exp in enumerate(expected):
        if not exp.strip() and not (inputs[i] if i < len(inputs) else "").strip():
            continue
        try:
            w = float((weights[i] if i < len(weights) else "1") or 1)
        except ValueError:
            w = 1.0
        cases.append({"input": (inputs[i] if i < len(inputs) else "").replace("\r\n", "\n"),
                      "expected_output": exp.replace("\r\n", "\n"), "is_hidden": str(i) in hidden, "weight": w})
    return {
        "type": request.form.get("type", "mcq"),
        "body_md": request.form.get("body_md", "").replace("\r\n", "\n").strip(),
        "explanation_md": request.form.get("explanation_md", "").replace("\r\n", "\n").strip() or None,
        "points": _float("points", 1.0),
        "difficulty": _int("difficulty"),
        "topic_id": _int("topic_id"),
        "code_language": request.form.get("code_language") or None,
        "starter_code": request.form.get("starter_code", "").replace("\r\n", "\n") or None,
        "is_active": request.form.get("is_active") == "on" if request.form.get("is_active_sent") else True,
        "subject_id": _int("subject_id"),
        "paper_id": _int("paper_id"),
        "section": (request.form.get("section") or "").strip() or None,
        "exam_year": _int("exam_year"),
        "source": request.form.get("source") or "lecturer",
        "model_answers": TextMarking.parse_model_answers(request.form.get("model_answers", "")),
        "keywords_text": request.form.get("keywords", "").replace("\r\n", "\n").strip(),
        "options": options,
        "test_cases": cases,
    }


def _clean(f: dict) -> dict:
    """Drop what does not belong to the chosen type (the form keeps every section)."""
    if f["type"] in ("short_answer", "essay"):
        try:
            f["keywords"] = TextMarking.parse_keywords(f.get("keywords_text", ""))
        except TextMarking.MarkingError as exc:
            f["keywords"], f["keywords_error"] = [], str(exc)
    else:
        f["model_answers"], f["keywords"] = [], []
    if f["type"] != "mcq":
        f["options"] = []
    if f["type"] != "code":
        f["test_cases"], f["code_language"], f["starter_code"] = [], None, None
    f["allow_multiple"] = sum(o["is_correct"] for o in f["options"]) > 1
    return f


def _after_save_target(question_id: int, course_id: int) -> str:
    """Return to the exercise/exam that asked for the question, adding it there."""
    add_to = request.form.get("add_to") or ""
    if add_to == "new-exam":
        return url_for("studio_tests.new_standalone_exam")
    kind, _unused, ident = add_to.partition(":")
    if kind == "exercise" and ident.isdigit():
        ex, _unused, _unused2 = _exercise_and_course(int(ident))   # 404 unless the user may edit it
        if question_id not in [q.question_id for q in ex.questions]:
            deps.exercises().add_question(ex.id, question_id)
        return url_for("studio_tests.edit_exercise", exercise_id=ex.id) + "#questions"
    if kind == "exam" and ident.isdigit():
        exam, _unused = _exam_and_course(int(ident))   # 404 unless the user may edit it
        if exam.kind == ExamKind.SCHEDULED and question_id not in [q.question_id for q in exam.questions]:
            deps.exams().set_questions(exam.id, [ExamQuestionBase(question_id=q.question_id, points=q.points) for q in exam.questions]
                                       + [ExamQuestionBase(question_id=question_id)])
        return url_for("studio_tests.edit_exam", exam_id=exam.id) + "#questions"
    return url_for("studio_tests.bank", course_id=course_id) if course_id else url_for("studio.index") + "#my-exams"


@bp.route("/questions/new", methods=["GET", "POST"])
def new_free_question():
    """A question without a course (for exams on their own)."""
    return new_question(None)


@bp.route("/courses/<int:course_id>/questions/new", methods=["GET", "POST"])
def new_question(course_id: int | None):
    course = deps.require_course_editor(course_id) if course_id is not None else None
    error = None
    form = {"type": request.args.get("type", "mcq"), "body_md": "", "points": 1, "topic_id": _int_arg("topic_id"),
            "options": [{"label": "", "is_correct": True}, {"label": "", "is_correct": False}], "test_cases": [],
            "code_language": "python", "is_active": True}
    if request.method == "POST":
        form = _clean(_question_form())
        try:
            _keywords_ok(form)
            q = deps.questions().create(QuestionCreate(**_topic_in(course, form)), author_id=g.user.id, reviewed=deps.is_admin())
        except (ValidationError, QuestionInvalidError, ServiceError, ValueError) as exc:
            error = _error_text(exc)
        else:
            flash(_("Question saved.") + _reopened_note(q.id, q.topic_id))
            return redirect(_after_save_target(q.id, course_id))
    return _question_page(course, form, None, error)


def _int_arg(name: str) -> int | None:
    v = request.args.get(name)
    return int(v) if v and v.isdigit() else None


@bp.route("/questions/<int:question_id>", methods=["GET", "POST"])
def edit_question(question_id: int):
    try:
        q = deps.questions().get(question_id)
    except QuestionNotFoundError:
        abort(404)
    if q.topic_id is None:   # a question of an exam on its own: its author (or an admin)
        if not (deps.is_admin() or q.author_id == g.user.id):
            abort(404)
        course = None
    else:
        course = deps.require_course_editor(deps.topics().get(q.topic_id).course_id)
    error = None
    form = q.model_dump(mode="json")
    if request.method == "POST":
        form = _clean(_question_form())
        form["type"] = q.type.value   # the type cannot change
        form = _clean(form)
        try:
            _keywords_ok(form)
            _topic_in(course, form)
            # one transaction (#78): a refused part leaves the question as it was
            deps.questions().update_with_answers(
                question_id,
                QuestionUpdate(**{k: form[k] for k in (
                    "body_md", "explanation_md", "points", "difficulty", "topic_id", "code_language", "starter_code",
                    "is_active", "allow_multiple", "subject_id", "paper_id", "section", "exam_year", "source",
                    "model_answers", "keywords")}),
                [QuestionOptionCreate(**o) for o in form["options"]],
                [QuestionTestCaseCreate(**t) for t in form["test_cases"]],
                reviewed=deps.is_admin(),
            )
        except (ValidationError, QuestionInvalidError, ServiceError, ValueError) as exc:
            error = _error_text(exc)
        else:
            flash(_("Question saved.") + _reopened_note(question_id, form["topic_id"]) + _live_note(question_id) + _remark_hint(question_id))
            return redirect(_after_save_target(question_id, course.id if course else None))
    return _question_page(course, form, q, error)


def _keywords_ok(form: dict) -> None:
    if form.get("keywords_error"):
        raise ValueError(form["keywords_error"])


def _topic_in(course, form: dict) -> dict:
    """A question of a course needs one of that course's topics; one without a course has none."""
    if course is None:
        form["topic_id"] = None
    elif form.get("topic_id") not in {t.id for t in _course_topics(course.id)}:
        raise ValueError("Pick one of this course's topics.")
    return form


def _reopened_note(question_id: int, topic_id: int | None) -> str:
    if deps.is_admin():
        return ""
    n = deps.review().reopen_for_question(question_id, topic_id)
    return f" {n} approved exercise(s)/exam(s) using it went back to admin review." if n else ""


def _question_page(course, form, question, error):
    catalog = deps.catalog()
    return render_template(
        "studio/question_edit.html", course=course, form=form, question=question, error=error,
        subject_groups=catalog.subject_groups(), papers=catalog.paper_choices(), sources=SOURCES,
        problems=fits(form, catalog.paper(form.get("paper_id"))),
        topics=_course_topics(course.id) if course else [], types=list(QuestionType), languages=list(CodeLanguage), runnable=RUNNABLE,
        add_to=request.values.get("add_to", ""), preview=render(form.get("body_md") or ""),
        keywords_text=form["keywords_text"] if "keywords_text" in form else TextMarking.keywords_text(form.get("keywords")),
        model_answers_text="\n\n".join(form.get("model_answers") or []),
        live_exams=_live_exams(question.id) if question is not None else [],
    ), (400 if error else 200)


@bp.post("/questions/<int:question_id>/delete")
def delete_question(question_id: int):
    q = deps.questions().get(question_id)
    if q.topic_id is None:
        if not (deps.is_admin() or q.author_id == g.user.id):
            abort(404)
        course = None
    else:
        course = deps.require_course_editor(deps.topics().get(q.topic_id).course_id)
    try:
        deps.questions().delete(question_id)
        flash(_("Question deleted."))
    except QuestionInUseError:
        deps.questions().deactivate(question_id)
        flash(_("This question is used in exercises or exams, so it was hidden instead of deleted."))
    return redirect(url_for("studio_tests.bank", course_id=course.id) if course else url_for("studio.index") + "#my-exams")


# ================================================================ exercises
def _exercise_and_course(exercise_id: int):
    try:
        ex = deps.exercises().get(exercise_id)
    except ServiceError:
        abort(404)
    topic = deps.topics().get(ex.topic_id)
    return ex, topic, deps.require_course_editor(topic.course_id)


@bp.post("/courses/<int:course_id>/exercises")
def new_exercise(course_id: int):
    deps.require_course_editor(course_id)
    topic_id = _int("topic_id")
    if topic_id not in [t.id for t in _course_topics(course_id)]:
        abort(400)
    try:
        ex = deps.exercises().create(ExerciseCreate(topic_id=topic_id, title=request.form.get("title", "").strip() or "New exercise",
                                                   max_exp=DEFAULT_EXP["exercise"]))
    except ValidationError as exc:
        flash(_error_text(exc))
        return redirect(url_for("studio.course", course_id=course_id) + "#exercises")
    return redirect(url_for("studio_tests.edit_exercise", exercise_id=ex.id))


@bp.route("/exercises/<int:exercise_id>", methods=["GET", "POST"])
def edit_exercise(exercise_id: int):
    ex, topic, course = _exercise_and_course(exercise_id)
    if request.method == "POST":
        action = request.form.get("action", "save")
        try:
            if action == "publish":
                review_action(deps.review(), "exercise", exercise_id, ex.title, ex.published, ex.review_status)
                return redirect(url_for("studio_tests.edit_exercise", exercise_id=exercise_id))
            if action == "save":
                fields = {"title": request.form.get("title", "").strip(), "retake_decay": _float("retake_decay", 0.5)}
                if deps.is_admin():
                    fields["max_exp"] = _int("max_exp", 0)
                elif (request.form.get("proposed_exp") or "").strip():   # a lecturer only proposes it
                    fields["proposed_exp"] = _int("proposed_exp")
                updated = deps.exercises().update(exercise_id, ExerciseUpdate(**fields))
                repriced = deps.progress().reprice_exercise(exercise_id) if (
                    updated.max_exp != ex.max_exp or updated.retake_decay != ex.retake_decay) else 0
                wanted = {int(x) for x in request.form.getlist("note_ids") if x.isdigit()}
                current = {n.id for n in deps.notes().list_for_course(course.id) if n.id in set(deps.exercises().note_ids_for_exercise(exercise_id))}
                for nid in wanted - current:
                    deps.exercises().attach_to_note(nid, exercise_id)
                for nid in current - wanted:
                    deps.exercises().detach_from_note(nid, exercise_id)
                flash(_("Exercise saved.") + (" " + _("The exp of %(n)s student(s) who took it was updated.", n=repriced) if repriced else ""))
            elif action == "add":
                qid = _int("question_id")
                if qid:
                    deps.exercises().add_question(exercise_id, qid)
            elif action in ("up", "down", "remove"):
                qid = _int("question_id")
                ids = [q.question_id for q in sorted(ex.questions, key=lambda q: q.position)]
                if qid in ids:
                    i = ids.index(qid)
                    if action == "remove":
                        ids.pop(i)
                    else:
                        j = i - 1 if action == "up" else i + 1
                        if 0 <= j < len(ids):
                            ids[i], ids[j] = ids[j], ids[i]
                    deps.exercises().set_questions(exercise_id, [ExerciseQuestionBase(question_id=q, position=p) for p, q in enumerate(ids)])
            elif action == "delete":
                deps.exercises().delete(exercise_id)
                flash(_("Exercise deleted."))
                return redirect(url_for("studio.course", course_id=course.id) + "#exercises")
            if not deps.is_admin() and deps.review().reopen_after_edit("exercise", exercise_id):
                flash(_("It was approved, so it is hidden again until an admin checks your changes."))
        except (ValidationError, ServiceError) as exc:
            flash(_("Not saved: ") + _error_text(exc))
        return redirect(url_for("studio_tests.edit_exercise", exercise_id=exercise_id) + ("#questions" if action != "save" else ""))
    ordered = sorted(ex.questions, key=lambda q: q.position)
    qs = {q.id: q for q in deps.questions().get_many([q.question_id for q in ordered])}
    bank = [q for q in deps.questions().list(course_id=course.id, active_only=True, limit=100) if q.id not in qs]
    notes = deps.notes().list_for_course(course.id)
    attached = set(deps.exercises().note_ids_for_exercise(exercise_id))
    return render_template("studio/exercise_edit.html", ex=ex, topic=topic, course=course, ordered=ordered, qs=qs,
                           bank=bank, notes=notes, attached=attached, topics={t.id: t for t in _course_topics(course.id)})


# ==================================================================== exams
def _exam_and_course(exam_id: int):
    """The exam and its course (None for an exam on its own: only its lecturer or an admin)."""
    try:
        exam = deps.exams().get(exam_id)
    except ServiceError:
        abort(404)
    if exam.course_id is None:
        if not (deps.is_admin() or exam.created_by == g.user.id):
            abort(404)
        return exam, None
    return exam, deps.require_course_editor(exam.course_id)


def _supervised_exam(exam_id: int):
    """(exam, course, manages): the exam's lecturers and admins manage it; the
    supervisors they added may watch it (results, live, end an attempt). 404 for anyone else."""
    try:
        exam = deps.exams().get(exam_id)
    except ServiceError:
        abort(404)
    course = deps.course_or_none(exam.course_id) if exam.course_id is not None else None
    if deps.is_admin() or (deps.can_author() and (deps.can_edit_course(course) if course else exam.created_by == g.user.id)):
        return exam, course, True
    if g.get("user") is not None and deps.supervisors().supervises(exam_id, g.user.id):
        return exam, course, False
    abort(404)


def _exam_form(kind: ExamKind) -> dict:
    data = {
        "title": request.form.get("title", "").strip(),
        "opens_at": parse_local(request.form.get("opens_at")),
        "closes_at": parse_local(request.form.get("closes_at")),
        "duration_minutes": _int("duration_minutes"),
        "questions_per_attempt": _int("questions_per_attempt"),
        "shuffle_questions": request.form.get("shuffle_questions") == "on",
        "shuffle_options": request.form.get("shuffle_options") == "on",
    }
    if kind == ExamKind.SYSTEM:
        data["opens_at"] = data["closes_at"] = None
    else:   # timed exam: 1 to MAX_SCHEDULED_ATTEMPTS attempts, the best score counts
        data["max_attempts"] = _int("max_attempts") or 1
    if not deps.is_admin() and (request.form.get("proposed_exp") or "").strip():
        data["proposed_exp"] = _int("proposed_exp")   # a lecturer proposes; an admin sets max_exp
    return data


def _admin_sets_exp(exam) -> int:
    """Only admins set an exam's exp. A lecturer's exam gives none until they do;
    then everyone who took it is paid (ProgressService.set_exam_exp). Returns
    how many students received exp."""
    if not deps.is_admin() or not (request.form.get("max_exp") or "").strip():
        return 0    # left empty: not set yet
    exp = max(0, _int("max_exp", 0))
    if exam.exp_set_at is not None and exp == exam.max_exp:
        return 0
    return deps.progress().set_exam_exp(exam.id, exp)


def _picked_questions() -> list[ExamQuestionBase]:
    picked = []
    for qid in request.form.getlist("question_ids"):
        if qid.isdigit():
            pts = _float(f"points_{qid}")
            picked.append(ExamQuestionBase(question_id=int(qid), points=pts))
    return picked


@bp.route("/exams/new", methods=["GET", "POST"])
def new_standalone_exam():
    """An exam for the lecturer's own students, without a course: they join with its code."""
    return new_exam(None)


@bp.route("/courses/<int:course_id>/exams/new", methods=["GET", "POST"])
def new_exam(course_id: int | None):
    course = deps.require_course_editor(course_id) if course_id is not None else None
    error = None
    kind = ExamKind(request.values.get("kind", "scheduled")) if request.values.get("kind") in ("scheduled", "system") else ExamKind.SCHEDULED
    if course is None:
        kind = ExamKind.SCHEDULED
    if request.method == "POST":
        try:
            data = _exam_form(kind)
            picked = _picked_questions()
            topic_ids = [int(t) for t in request.form.getlist("topic_ids") if t.isdigit()]
            max_attempts = data.pop("max_attempts", None) if kind == ExamKind.SCHEDULED else _int("max_attempts")
            proposed = data.pop("proposed_exp", None)
            exam = deps.exams().create(ExamCreate(
                course_id=course_id, kind=kind, max_attempts=max_attempts, max_exp=0, **data,
                question_ids=[p.question_id for p in picked] if kind == ExamKind.SCHEDULED else [],
                topic_ids=topic_ids if kind == ExamKind.SYSTEM else [],
            ), created_by=g.user.id)
            if kind == ExamKind.SCHEDULED and any(p.points for p in picked):
                deps.exams().set_questions(exam.id, picked)
            if proposed is not None:
                deps.exams().update(exam.id, ExamUpdate(proposed_exp=proposed))
            _admin_sets_exp(exam)
        except (ValidationError, ServiceError, ValueError) as exc:
            error = _error_text(exc)
        else:
            flash(_("Exam created as a draft. Publish it when it is ready."))
            return redirect(url_for("studio_tests.edit_exam", exam_id=exam.id))
    return _exam_page(course, None, kind, error)


@bp.route("/exams/<int:exam_id>", methods=["GET", "POST"])
def edit_exam(exam_id: int):
    exam, course = _exam_and_course(exam_id)
    error = None
    if request.method == "POST":
        action = request.form.get("action", "save")
        try:
            if action == "save":
                data = _exam_form(exam.kind)
                deps.exams().update(exam_id, ExamUpdate(**data))
                if exam.kind == ExamKind.SCHEDULED:
                    deps.exams().set_questions(exam_id, _picked_questions())
                else:
                    deps.exams().set_topics(exam_id, [int(t) for t in request.form.getlist("topic_ids") if t.isdigit()])
                msg = _("Exam saved.")
                paid = _admin_sets_exp(exam)
                if paid:
                    msg += " " + _("The exp of %(n)s student(s) who took it was updated.", n=paid)
                if exam.kind == ExamKind.SYSTEM and not deps.is_admin() and deps.review().reopen_after_edit("exam", exam_id):
                    msg += " It was approved, so it is hidden again until an admin checks your changes."
                flash(msg)
            elif action in ("publish", "unpublish"):
                if exam.kind == ExamKind.SCHEDULED and not deps.is_admin():
                    # a lecturer's exam for their own students: no review needed
                    if action == "publish":
                        deps.review().publish_direct("exam", exam_id, published=True)
                        flash(_("Published: your students can see this exam."))
                    else:
                        deps.review().hide("exam", exam_id)
                        flash(_("Back to draft."))
                else:
                    review_action(deps.review(), "exam", exam_id, exam.title, exam.published, exam.review_status)
            elif action == "join":
                emails = [e for e in request.form.get("allowed_emails", "").replace(",", "\n").replace(";", "\n").split("\n")]
                deps.exams().set_join(exam_id, enabled=request.form.get("join_enabled") == "on",
                                      mode=request.form.get("join_mode", "anyone"),
                                      guest_results=request.form.get("guest_results", "graded"), emails=emails,
                                      entry_check=request.form.get("entry_check") == "on",
                                      photo_wall=request.form.get("photo_wall") == "on")
                flash(_("Join settings saved."))
            elif action in ("reopen", "extend", "unextend"):
                if not deps.is_admin():
                    abort(404)
                _reopen_action(exam, action)
            elif action == "move":
                if not deps.is_admin():
                    abort(404)
                target = request.form.get("course_id", "")
                moved = deps.exams().move_to_course(exam_id, int(target) if target.isdigit() else None)
                if moved.course_id is None and not moved.join_code:
                    deps.exams().new_code(exam_id)
                flash(_("Exam moved. Its attempts and marks went with it.") if moved.course_id
                      else _("The exam is now on its own: students join it with its code."))
            elif action == "add_supervisor":
                added = deps.supervisors().add(exam_id, request.form.get("supervisor_email", ""), g.user.id)
                if added["new"]:
                    _tell_supervisor(exam, added)
                    flash(_("%(name)s can now supervise this exam. They were sent an email with the link.", name=added["name"]))
                else:
                    flash(_("%(name)s already supervises this exam.", name=added["name"]))
            elif action == "remove_supervisor":
                deps.supervisors().remove(exam_id, int(request.form.get("user_id", "0") or 0))
                flash(_("Supervisor removed."))
            elif action == "new_code":
                deps.exams().new_code(exam_id)
                flash(_("New code made: the old one no longer works."))
            elif action == "delete":
                deps.exams().delete(exam_id)
                flash(_("Exam deleted."))
                return redirect(url_for("studio.course", course_id=course.id) + "#exams" if course else url_for("studio.index") + "#my-exams")
        except SupervisorAccountNotFoundError as exc:
            error = _("No Studiamo account uses %(email)s. Ask them to register first, then add them.", email=exc.email or "?")
        except SupervisorIsOwnerError:
            error = _("That is you: you already supervise your own exam.")
        except (ValidationError, ServiceError, ValueError) as exc:
            error = _error_text(exc)
        if not error:
            return redirect(url_for("studio_tests.edit_exam", exam_id=exam_id) + ("#supervisors" if "supervisor" in action else ""))
        exam = deps.exams().get(exam_id)
    return _exam_page(course, exam, exam.kind, error)


def _tell_supervisor(exam, person: dict) -> None:
    """Best effort: an email with the link to the results page."""
    from flask import current_app

    from src.mail.Mailer import Email

    link = url_for("studio_tests.exam_results", exam_id=exam.id, _external=True)
    when = exam.opens_at.astimezone(tz()).strftime("%d %b %Y, %H:%M") if exam.opens_at else ""
    text = (f"Hello {person['name']},\n\n{g.user.name} added you as a supervisor of the exam \"{exam.title}\""
            f"{' (opens ' + when + ')' if when else ''} on Studiamo.\n\nDuring the exam, open this page to follow the students live, "
            f"watch or listen to one of them, or end an attempt:\n{link}\n\nYou need to be logged in with {person['email']}.\n")
    html = (f"<p>Hello {escape(person['name'])},</p><p>{escape(g.user.name)} added you as a supervisor of the exam "
            f"<strong>{escape(exam.title)}</strong>{' (opens ' + escape(when) + ')' if when else ''} on Studiamo.</p>"
            f"<p>During the exam, open this page to follow the students live, watch or listen to one of them, or end an attempt:</p>"
            f"<p><a href=\"{link}\">{escape(link)}</a></p><p>You need to be logged in with {escape(person['email'])}.</p>")
    try:
        current_app.extensions["mailer"].send(Email(to=person["email"], subject=f"Supervise: {exam.title}", text=text, html=html))
    except Exception:  # noqa: BLE001  the supervisor is added either way
        current_app.logger.warning("could not email the new supervisor", exc_info=True)


def _reopen_action(exam, action: str) -> None:
    """Admins reopen a finished exam: for everyone (new closing time and attempts),
    or for chosen people only (extra attempts until a closing time of their own)."""
    if action == "unextend":
        deps.exams().remove_extension(exam.id, request.form.get("email", ""))
        flash(_("Removed."))
        return
    closes = parse_local(request.form.get("closes_at"))
    if closes is None or closes <= datetime.now(UTC):
        raise ValueError(_("Give a closing time in the future."))
    if action == "reopen":
        attempts = _int("max_attempts") or exam.max_attempts or 1
        deps.exams().update(exam.id, ExamUpdate(closes_at=closes, max_attempts=attempts))
        flash(_("Reopened for everyone until %(value)s, %(n)s attempt(s) each.", value=to_local(closes).replace("T", " "), n=attempts))
        return
    emails = [e for e in re.split(r"[\s,;]+", request.form.get("emails", "")) if e]
    n = deps.exams().extend(exam.id, emails, closes_at=closes, extra_attempts=_int("extra_attempts", 1), created_by=g.user.id)
    _tell_extended(exam, emails, closes)
    flash(_("Reopened for %(n)s person(s) until %(value)s. They were sent an email.", n=n, value=to_local(closes).replace("T", " ")))


def _tell_extended(exam, emails: list[str], closes) -> None:
    """Best effort: each person learns the exam is open again for them, with the link."""
    from flask import current_app

    from src.mail.Mailer import Email

    when = closes.astimezone(tz()).strftime("%d %b %Y, %H:%M")
    for email in {e.strip().lower() for e in emails if "@" in e}:
        known = deps.db().fetch_all("select 1 from users where lower(email) = :e", {"e": email})
        link = (url_for("tests.exam", exam_id=exam.id, _external=True) if known or not exam.join_code
                else url_for("join.join", code=deps.exams().display_code(exam.join_code), _external=True))
        text = (f"Hello,\n\nThe exam \"{exam.title}\" was reopened for you on Studiamo. You can sit it until {when}:\n{link}\n")
        html = (f"<p>Hello,</p><p>The exam <strong>{escape(exam.title)}</strong> was reopened for you on Studiamo. "
                f"You can sit it until {escape(when)}:</p><p><a href=\"{link}\">{escape(link)}</a></p>")
        try:
            current_app.extensions["mailer"].send(Email(to=email, subject=f"Reopened for you: {exam.title}", text=text, html=html))
        except Exception:  # noqa: BLE001  the extension stands either way
            current_app.logger.warning("could not email %s about the reopened exam", email, exc_info=True)


def _all_courses() -> list[dict]:
    from src.admin.AdminListService import AdminListService

    return AdminListService(deps.db()).courses()


def _exam_page(course, exam, kind, error):
    if course is not None:
        bank = deps.questions().list(course_id=course.id, active_only=True, limit=100)
    else:   # an exam on its own: the lecturer's own questions
        bank = deps.questions().list(author_id=g.user.id if not (exam and deps.is_admin()) else exam.created_by,
                                     active_only=True, limit=100)
    chosen = {q.question_id: q.points for q in exam.questions} if exam else {}
    # the bank shows 100 questions: add the chosen ones it missed, or saving would drop them from the pool
    shown = {q.id for q in bank}
    bank = list(bank) + [deps.questions().get(qid) for qid in chosen if qid not in shown]
    return render_template(
        "studio/exam_edit.html", course=course, exam=exam, kind=kind, error=error, bank=bank, chosen=chosen,
        topics=_course_topics(course.id) if course else [], chosen_topics={t.topic_id for t in exam.topics} if exam else set(),
        to_local=to_local, tzname=os.getenv("APP_TIMEZONE", "UTC"), now=datetime.now(UTC),
        pool=deps.exams().pool_size(exam.id) if exam else None,
        allowed_emails=deps.exams().allowed_emails(exam.id) if exam else [],
        supervisors=deps.supervisors().list(exam.id) if exam else [],
        admin_view=bool(exam) and deps.is_admin(),
        all_courses=_all_courses() if exam and deps.is_admin() else [],
        extensions=deps.exams().extensions(exam.id) if exam and deps.is_admin() and kind == ExamKind.SCHEDULED else [],
        join_code=deps.exams().display_code(exam.join_code) if exam else "",
        join_url=url_for("join.join", code=deps.exams().display_code(exam.join_code), _external=True) if exam and exam.join_code else "",
    ), (400 if error else 200)


# ================================================================== results
@bp.get("/exams/<int:exam_id>/results")
def exam_results(exam_id: int):
    exam, course, manages = _supervised_exam(exam_id)
    from src.attempt.service.ExamPhotoService import ExamPhotoService
    from src.exam.service.GuestService import GuestService

    attempts = deps.attempts().list_attempts_for_exam(exam_id)
    if request.args.get("stamp"):      # the page asks every few seconds whether anything changed
        return jsonify(stamp=results_stamp(attempts))
    names, guests = {}, {}
    for a in attempts:
        if a.guest_id is not None and a.guest_id not in guests:
            guests[a.guest_id] = GuestService(deps.db()).get(a.guest_id)
        elif a.student_id is not None and a.student_id not in names:
            try:
                names[a.student_id] = deps.users().get_public(a.student_id)
            except ServiceError:
                names[a.student_id] = None
    unsent = sum(1 for a in attempts if a.guest_id and a.status.value == "graded" and not guests[a.guest_id].results_sent_at)
    best_ids = best_attempts(attempts) if (exam.max_attempts or 1) > 1 else set()
    return render_template("studio/exam_results.html", exam=exam, course=course, attempts=attempts, names=names, best_ids=best_ids,
                           guests=guests, unsent=unsent, marks=deps.progress().exam_results(exam_id),
                           integrity={a.id: integrity_summary(a) for a in attempts},
                           stamp=results_stamp(attempts), manages=manages,
                           photo_counts=ExamPhotoService(deps.db()).counts(exam_id),
                           live=is_open(exam) or any(a.status.value == "in_progress" for a in attempts))


def best_attempts(attempts) -> set[int]:
    """The id of each person's best graded attempt (the one that counts)."""
    best = {}
    for a in attempts:
        if a.status.value != "graded":
            continue
        who = ("g", a.guest_id) if a.guest_id else ("s", a.student_id)
        if who not in best or (a.score_pct or 0) > (best[who].score_pct or 0):
            best[who] = a
    return {a.id for a in best.values()}


def results_stamp(attempts) -> str:
    """Changes whenever an attempt starts, is submitted or graded, or records an event."""
    import hashlib

    seen = [(a.id, a.status.value, a.score_pct, len(a.integrity_events or []), a.auto_submitted) for a in attempts]
    return hashlib.sha1(repr(seen).encode()).hexdigest()[:16]


def _live_exams(question_id: int) -> list[str]:
    """Exams being sat with this question right now (#76): open now with it in the
    pool, or with an attempt in progress that drew it."""
    rows = deps.db().fetch_all(
        """select distinct x.id, x.title from exams x
            where x.id in (select eq.exam_id from exam_questions eq join exams e on e.id = eq.exam_id
                            where eq.question_id = :q and e.opens_at <= now() and e.closes_at > now())
               or x.id in (select a.exam_id from exam_attempt_questions aq join exam_attempts a on a.id = aq.attempt_id
                            where aq.question_id = :q and a.status = 'in_progress')
            order by x.id""", {"q": question_id})
    return [r["title"] for r in rows]


def _live_note(question_id: int) -> str:
    live = _live_exams(question_id)
    if not live:
        return ""
    return " " + _("It is in an exam being sat now (%(exams)s): students already sitting it keep the version they started with. To apply this change to their marks, re-mark the exam.",
                   exams=", ".join(f"“{t}”" for t in live[:3]))


def _remark_hint(question_id: int) -> str:
    """After a question is changed: the exams already marked with it, to re-mark."""
    rows = deps.db().fetch_all(
        """select distinct x.id, x.title from exam_attempt_questions aq join exam_attempts a on a.id = aq.attempt_id
             join exams x on x.id = a.exam_id
            where aq.question_id = :q and a.status in ('submitted', 'graded') order by x.id""", {"q": question_id})
    if not rows:
        return ""
    return " " + _("Attempts already marked with it: re-mark them from the results of %(exams)s.",
                   exams=", ".join(f"“{r['title']}”" for r in rows[:5]))


@bp.post("/exams/<int:exam_id>/remark")
def remark_exam(exam_id: int):
    """Mark every submitted attempt again with the current answer keys and points."""
    exam, course, manages = _supervised_exam(exam_id)
    if not manages:
        abort(404)
    done = deps.attempts().remark_exam(exam_id)
    flash(_("Re-marked %(n)s attempt(s): %(changed)s changed. Best marks and exp were updated.", n=done["attempts"], changed=done["changed"]))
    return redirect(url_for("studio_tests.exam_results", exam_id=exam_id))


@bp.post("/exams/<int:exam_id>/attempts/<int:attempt_id>/submit")
def submit_for_student(exam_id: int, attempt_id: int):
    """End an unfinished attempt now: it is graded on the answers its exam page saved."""
    from src.attempt.service.AttemptErrors import AttemptAlreadySubmittedError

    _supervised_exam(exam_id)
    svc = deps.attempts()
    try:
        if svc.get_exam_attempt(attempt_id).exam_id != exam_id:
            abort(404)
        result = svc.submit_for_student(attempt_id)
    except AttemptNotFoundError:
        abort(404)
    except AttemptAlreadySubmittedError:
        flash(_("That attempt was already submitted."))
    else:
        flash(_("Attempt submitted: %(score)s%% on the answers saved so far.", score="%g" % (result.attempt.score_pct or 0))
              if not result.pending_manual else _("Attempt submitted. Some answers wait for your grading."))
    return redirect(url_for("studio_tests.exam_results", exam_id=exam_id))


def _live():
    from src.attempt.service.ExamLiveService import ExamLiveService

    return ExamLiveService(deps.db())


def _live_json(run):
    from src.attempt.service.AttemptErrors import AttemptAlreadySubmittedError

    try:
        return jsonify(run())
    except (AttemptNotFoundError, NotFoundError):
        abort(404)
    except AttemptAlreadySubmittedError:
        return jsonify(error=_("This attempt is already submitted.")), 409
    except ServiceError as exc:
        return jsonify(error=str(exc)), 409


@bp.post("/exams/<int:exam_id>/attempts/<int:attempt_id>/av")
def live_request(exam_id: int, attempt_id: int):
    """Ask a student's exam page for its camera (video), microphone (audio) or both."""
    _supervised_exam(exam_id)
    return _live_json(lambda: _live().request(exam_id, attempt_id, g.user.id, request.form.get("kind", "")))


@bp.get("/exams/<int:exam_id>/av/<int:session_id>")
def live_state(exam_id: int, session_id: int):
    _supervised_exam(exam_id)
    return _live_json(lambda: _live().get(exam_id, session_id))


@bp.post("/exams/<int:exam_id>/av/<int:session_id>/answer")
def live_answer(exam_id: int, session_id: int):
    _supervised_exam(exam_id)
    return _live_json(lambda: _live().answer(exam_id, session_id, request.form.get("sdp", "")))


@bp.post("/exams/<int:exam_id>/av/<int:session_id>/stop")
def live_stop(exam_id: int, session_id: int):
    _supervised_exam(exam_id)
    return _live_json(lambda: _live().stop(exam_id, session_id) or {"ok": True})


@bp.get("/exams/<int:exam_id>/results.xlsx")
def export_results(exam_id: int):
    """Every attempt at the exam as an Excel sheet."""
    import io
    import re

    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    from src.exam.service.GuestService import GuestService

    exam, course = _exam_and_course(exam_id)
    zone = tz()
    guests, users = {}, {}
    wb = Workbook()
    ws = wb.active
    ws.title = "Results"
    head = [_("Name"), _("Email"), _("Type"), _("Attempt"), _("Status"), _("Score (%)"), _("Points"), _("Out of"),
            _("Started"), _("Submitted"), _("Time (min)"), _("During the exam"), _("Check"), _("Counts (best)")]
    ws.append(head)
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="5B2A86")
    rows = deps.attempts().list_attempts_for_exam(exam_id)
    best_ids = best_attempts(rows)
    for a in rows:
        if a.guest_id is not None:
            if a.guest_id not in guests:
                guests[a.guest_id] = GuestService(deps.db()).get(a.guest_id)
            who, kind = guests[a.guest_id], _("Guest")
        else:
            if a.student_id not in users:
                try:
                    users[a.student_id] = deps.users().get(a.student_id)
                except ServiceError:
                    users[a.student_id] = None
            who, kind = users[a.student_id], _("Student")
        info = integrity_summary(a)
        ws.append([who.name if who else str(a.student_id), who.email if who else "", kind, a.attempt_no,
                   a.status.value.replace("_", " "), a.score_pct, a.points_earned, a.points_possible,
                   a.started_at.astimezone(zone).replace(tzinfo=None) if a.started_at else None,
                   a.submitted_at.astimezone(zone).replace(tzinfo=None) if a.submitted_at else None,
                   round(a.duration_seconds / 60, 1) if a.duration_seconds else None,
                   info["text"], _("CHECK") if info["flagged"] else "", "✓" if a.id in best_ids else ""])
    for row in ws.iter_rows(min_row=2):
        for cell in row[8:10]:
            cell.number_format = "yyyy-mm-dd hh:mm"
    for i, width in enumerate((26, 32, 10, 9, 12, 11, 9, 9, 18, 18, 11, 60, 8, 13), 1):
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    buf = io.BytesIO()
    wb.save(buf)
    name = re.sub(r"[^A-Za-z0-9_-]+", "_", exam.title).strip("_") or f"exam_{exam_id}"
    return Response(buf.getvalue(), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}_results.xlsx"',
                             "Cache-Control": "private, no-store"})


EVENT_WORDS = {"left_window": ("left the exam", "left the exam {n} times"),
               "left_fullscreen": ("left full screen", "left full screen {n} times"),
               "back": ("tried to go back", "tried to go back {n} times"),
               "leave_link": ("clicked a link out", "clicked links out {n} times"),
               "small_window": ("made the exam window smaller", "made the exam window smaller {n} times"),
               "page_closed": ("closed or reloaded the page", "closed or reloaded the page {n} times"),
               "copy": ("tried to copy", "tried to copy"), "paste": ("tried to paste", "tried to paste"),
               "context_menu": ("right-clicked", "right-clicked"),
               "no_fullscreen": ("no full screen on this device", "no full screen on this device"),
               "av_denied": ("refused the camera/microphone", "refused the camera/microphone"),
               "av_failed": ("camera/microphone did not start", "camera/microphone did not start {n} times"),
               "av_blocked": ("camera blocked in the browser's settings", "camera blocked in the browser's settings"),
               "av_no_device": ("no camera/microphone on the device", "no camera/microphone on the device"),
               "av_in_use": ("camera used by another app", "camera used by another app {n} times"),
               "av_in_app": ("opened inside WhatsApp/Facebook (no camera there)", "opened inside WhatsApp/Facebook (no camera there)"),
               "av_unsupported": ("browser cannot use a camera", "browser cannot use a camera")}


def integrity_summary(attempt) -> dict:
    """What happened during an exam attempt, for the lecturer: a short line, a flag, and the timeline."""
    from collections import Counter

    events = attempt.integrity_events or []
    counts = Counter(e.get("type") for e in events)
    parts = [(one if n == 1 else many.format(n=n)) for t, (one, many) in EVENT_WORDS.items() if (n := counts.get(t))]
    if attempt.auto_submitted == "left":
        parts.insert(0, "submitted automatically after leaving")
    elif attempt.auto_submitted == "fullscreen":
        parts.insert(0, "submitted automatically after leaving full screen")
    elif attempt.auto_submitted == "back":
        parts.insert(0, "chose to leave (submitted)")
    elif attempt.auto_submitted == "lecturer":
        parts.insert(0, "submitted by the lecturer")
    late = next((e for e in events if e.get("type") == "late_submit"), None)
    if late is not None:
        parts.append(f"submitted {late.get('seconds', '?')} s after the time")
    timeline = "\n".join(f"{e.get('at', '')[11:19]}  {e.get('type', '').replace('_', ' ')}" for e in events)
    flagged = bool(attempt.auto_submitted not in (None, "lecturer") or counts.get("left_window") or counts.get("page_closed") or counts.get("av_denied") or counts.get("av_blocked")
                   or counts.get("left_fullscreen", 0) > 1)
    started = counts.get("started_fullscreen") or counts.get("no_fullscreen")
    if not events:
        parts = ["nothing recorded"]
    elif not parts and started:
        parts = ["stayed in the exam"]
    return {"text": "; ".join(parts), "flagged": flagged, "timeline": timeline}


@bp.post("/exams/<int:exam_id>/email-results")
def email_guest_results(exam_id: int):
    """Send every graded guest their result (those not sent yet)."""
    from src.web.join import send_guest_result

    exam, course = _exam_and_course(exam_id)
    sent = 0
    best = {}   # several attempts: each guest is sent their best one
    for a in deps.attempts().list_attempts_for_exam(exam_id):
        if a.guest_id and a.status.value == "graded" and (a.guest_id not in best or (a.score_pct or 0) > (best[a.guest_id].score_pct or 0)):
            best[a.guest_id] = a
    for a in best.values():
        if send_guest_result(a.id, only_if_unsent=True):
            sent += 1
    flash(_('Results emailed to %(sent)s guest%(value)s.', sent=sent, value='s' if sent != 1 else '') if sent else _("No guest result was waiting to be sent."))
    return redirect(url_for("studio_tests.exam_results", exam_id=exam_id))


@bp.get("/courses/<int:course_id>/grading")
def grading(course_id: int):
    course = deps.require_course_editor(course_id)
    return render_template(
        "studio/grading.html", course=course,
        exercise_attempts=deps.attempts().pending_exercise_attempts(course_id=course_id),
        exam_attempts=deps.attempts().pending_exam_attempts(course_id=course_id),
    )


@bp.route("/grade/<kind>/<int:attempt_id>", methods=["GET", "POST"])
def grade(kind: str, attempt_id: int):
    if kind not in ("exercise", "exam"):
        abort(404)
    svc = deps.attempts()
    try:
        attempt = svc.get_exercise_attempt(attempt_id) if kind == "exercise" else svc.get_exam_attempt(attempt_id)
    except AttemptNotFoundError:
        abort(404)
    if kind == "exercise":
        topic = deps.topics().get(deps.exercises().get(attempt.exercise_id).topic_id)
        course = deps.require_course_editor(topic.course_id)
    else:
        exam_obj, course = _exam_and_course(attempt.exam_id)
    record = svc.read_record(kind, attempt_id)
    pending = Grading.pending_ids(record)
    suggested = Grading.suggested_marks(record)
    error = None
    if request.method == "POST":
        try:
            points = {qid: float((request.form.get(f"points_{qid}") or "").replace(",", ".")) for qid in pending}
            grade_data = ManualGrade(points=points, comment_md=request.form.get("comment_md") or None)
            if kind == "exercise":
                svc.grade_exercise_attempt(attempt_id, grade_data, grader_id=g.user.id)
            else:
                svc.grade_exam_attempt(attempt_id, grade_data, grader_id=g.user.id)
        except (ValueError, ValidationError, ManualGradeInvalidError, AttemptNotAwaitingGradingError) as exc:
            error = _("Enter points for every question: ") + _error_text(exc)
        else:
            if kind == "exam" and attempt.guest_id and exam_obj.guest_results == "graded":
                from src.web.join import send_guest_result

                send_guest_result(attempt_id)
                flash(_("Graded. The result was emailed to the guest."))
            else:
                flash(_("Graded. The student's mark, exp and rank are updated."))
            if course is None:
                return redirect(url_for("studio_tests.exam_results", exam_id=attempt.exam_id))
            return redirect(url_for("studio_tests.grading", course_id=course.id))
    return render_template("studio/grade.html", kind=kind, attempt=attempt, course=course, pending=pending,
                           suggested=suggested, record=render(strip_marker(record)), error=error)


def strip_marker(record: str) -> str:
    """The attempt record without its machine-readable first lines."""
    return "\n".join(l for l in record.splitlines() if not l.startswith("<!-- studiamo:"))
