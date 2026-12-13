"""Taking exercises and exams (students), and seeing the results.

  /exercises/<id>             overview: best score, attempts, Start (anyone may look)
  /exercises/<id>/take        the questions (starts, or resumes the open attempt)
  /exams/<id>                 lobby: rules, attempts left, Start
  /exams/attempts/<id>        the exam, with a timer; reload-safe (resume)
  /results/<kind>/<id>        score, exp and the review (the attempt record)

Answers are graded by AttemptService; the review is the attempt's md record,
rendered with Studiamo Markdown. A scheduled exam's review (correct answers)
is only shown once the exam has closed, so it cannot leak to others.
"""

from __future__ import annotations

from datetime import UTC, datetime

from flask import Blueprint, abort, flash, g, redirect, render_template, request, session, url_for
from flask_babel import gettext as _, lazy_gettext as _l
from pydantic import ValidationError

from src.attempt.AttemptStatus import AttemptStatus
from src.attempt.AttemptSubmitDto import AnswerSubmit, AttemptSubmit
from src.attempt.service.AttemptErrors import (
    AttemptAlreadySubmittedError,
    AttemptNotFoundError,
    AttemptNotYoursError,
    ExamAttemptsExhaustedError,
    NoQuestionsError,
)
from src.base.ServiceErrors import ServiceError
from src.content.StudiamoMarkdown import render
from src.exam.models.Exam import ExamKind
from src.exam.service.ExamErrors import ExamNotOpenError, ExamNotPublishedError
from src.exam.service.ExamService import is_open, opens_in
from src.exercise.service.ExerciseErrors import ExerciseNotPublishedError
from src.question.models.Question import QuestionType
from src.web import deps
from src.web.security import login_required, roles_required
from src.web.studio_tests import strip_marker

bp = Blueprint("tests", __name__)


def _answers(questions) -> AttemptSubmit:
    answers = []
    for q in questions:
        if q.type == QuestionType.MCQ:
            ids = [int(x) for x in request.form.getlist(f"q{q.id}") if x.isdigit()]
            if ids:
                answers.append(AnswerSubmit(question_id=q.id, selected_option_ids=ids))
        else:
            text = (request.form.get(f"q{q.id}") or "").replace("\r\n", "\n")
            if text.strip():
                answers.append(AnswerSubmit(question_id=q.id, answer_text=text))
    return AttemptSubmit(answers=answers)


def _rendered(questions) -> dict[int, str]:
    return {q.id: render(q.body_md).html for q in questions}


# ================================================================ exercises
@bp.get("/exercises/<int:exercise_id>")
def exercise(exercise_id: int):
    try:
        ex = deps.exercises().get(exercise_id)
    except ServiceError:
        abort(404)
    topic = deps.topics().get(ex.topic_id)
    course = deps.course_or_404(topic.course_id)
    editor = deps.can_edit_course(course)
    if not ex.published and not editor:
        abort(404)
    mark = attempts = None
    if g.user and "student" in g.roles:
        mark = deps.progress().exercise_mark(g.user.id, exercise_id)
        attempts = deps.attempts().list_exercise_attempts(g.user.id, exercise_id=exercise_id)
    return render_template("tests/exercise.html", ex=ex, topic=topic, course=course, editor=editor, mark=mark, attempts=attempts or [])


@bp.route("/exercises/<int:exercise_id>/take", methods=["GET", "POST"])
@roles_required("student")
def take_exercise(exercise_id: int):
    try:
        started = deps.attempts().start_exercise(g.user.id, exercise_id)
    except (ExerciseNotPublishedError, NoQuestionsError) as exc:
        flash(str(exc))
        return redirect(url_for("tests.exercise", exercise_id=exercise_id))
    except ServiceError:
        abort(404)
    ex = deps.exercises().get(exercise_id)
    if request.method == "POST" and request.form.get("attempt_id") == str(started.attempt.id):
        try:
            result = deps.attempts().submit_exercise(started.attempt.id, g.user.id, _answers(started.questions))
        except ValidationError:
            flash(_("Some answers could not be read. Please try again."))
        except AttemptAlreadySubmittedError:
            pass
        else:
            _flash_result(result)
            return redirect(url_for("tests.result", kind="exercise", attempt_id=started.attempt.id))
    return render_template("tests/take.html", kind="exercise", title=ex.title, started=started, questions=started.questions,
                           bodies=_rendered(started.questions), action=url_for("tests.take_exercise", exercise_id=exercise_id),
                           deadline=None, back=url_for("tests.exercise", exercise_id=exercise_id))


def _flash_result(result) -> None:
    if result.late:
        flash(_("Submitted after the time was up: the answers could not be counted."))
    elif result.pending_manual:
        flash(_('Submitted. Some answers are graded by your lecturer; your score and exp follow then.'))
    else:
        flash(_('Submitted: %(score_pct)s%% · +%(exp_awarded)s exp.', score_pct=f'{result.attempt.score_pct:g}', exp_awarded=result.exp_awarded))


# ==================================================================== exams
def personal_extension(exam, email: str | None, now: datetime) -> dict | None:
    """An admin reopened this exam for this person (more attempts, later close), still valid."""
    if exam.kind.value != "scheduled" or not exam.opens_at or now < exam.opens_at:
        return None
    ext = deps.exams().extension_for(exam.id, email)
    return ext if ext and ext["closes_at"] > now else None


@bp.get("/exams/<int:exam_id>")
def exam(exam_id: int):
    try:
        exam = deps.exams().get_public(exam_id)
    except ServiceError:
        abort(404)
    full = deps.exams().get(exam_id)
    course = deps.course_or_404(exam.course_id) if exam.course_id is not None else None
    editor = deps.can_edit_course(course) if course else bool(g.user and (g.is_admin or full.created_by == g.user.id))
    supervising = bool(g.user) and not editor and deps.supervisors().supervises(exam_id, g.user.id)
    if not exam.published and not editor and not supervising:
        abort(404)
    if not editor and not supervising and not _may_take(full):
        abort(404)      # an exam on its own is only reached with its code
    attempts, mark, open_attempt = [], None, None
    if g.user and "student" in g.roles:
        attempts = deps.attempts().list_exam_attempts(g.user.id, exam_id=exam_id)
        mark = deps.progress().exam_mark(g.user.id, exam_id)
        open_attempt = next((a for a in attempts if a.status == AttemptStatus.IN_PROGRESS), None)
    now = datetime.now(UTC)
    ext = personal_extension(full, g.user.email if g.user else None, now)
    left = None if exam.max_attempts is None else max(0, exam.max_attempts + (ext["extra_attempts"] if ext else 0) - len(attempts))
    check = deps.entry_checks().get_for(exam_id, student_id=g.user.id) if full.entry_check and g.user and "student" in g.roles else None
    return render_template("tests/exam.html", exam=exam, course=course, editor=editor, attempts=attempts, mark=mark,
                           open_attempt=open_attempt, left=left, is_open=is_open(full, now) or bool(ext), now=now, extension=ext,
                           opens_in=opens_in(full, now),
                           entry_check=full.entry_check, check=check, supervising=supervising,
                           pool=deps.exams().pool_size(exam_id))


@bp.post("/exams/<int:exam_id>/start")
@roles_required("student")
def start_exam(exam_id: int):
    from src.web.entry_check import needs_check

    exam = deps.exams().get(exam_id)
    if deps.supervisors().supervises(exam_id, g.user.id):
        flash(_("You supervise this exam, so you cannot take it."))
        return redirect(url_for("tests.exam", exam_id=exam_id))
    if not _may_take(exam):
        flash(_("This exam needs its code: use Join an exam."))
        return redirect(url_for("join.join"))
    if needs_check(exam, student_id=g.user.id):
        flash(_("Your lecturer checks everyone before this exam. Do the check first."))
        return redirect(url_for("entry_check.student_check", exam_id=exam_id))
    try:
        started = deps.attempts().start_exam(g.user.id, exam_id)
    except (ExamNotOpenError, ExamNotPublishedError, ExamAttemptsExhaustedError, NoQuestionsError) as exc:
        flash(str(exc))
        return redirect(url_for("tests.exam", exam_id=exam_id))
    return redirect(url_for("tests.take_exam", attempt_id=started.attempt.id))


@bp.route("/exams/attempts/<int:attempt_id>", methods=["GET", "POST"])
@roles_required("student")
def take_exam(attempt_id: int):
    svc = deps.attempts()
    try:
        started = svc.resume_exam(attempt_id, g.user.id)
    except AttemptAlreadySubmittedError:
        if request.method == "GET" and svc.get_exam_attempt(attempt_id).auto_submitted == "lecturer":
            flash(str(AUTO_MESSAGES["lecturer"]))     # the exam page reloads when the lecturer ends it
        return redirect(url_for("tests.result", kind="exam", attempt_id=attempt_id))
    except (AttemptNotFoundError, AttemptNotYoursError):
        abort(404)
    if request.method == "POST":
        try:
            auto = request.form.get("auto_submit") or None
            result = svc.submit_exam(attempt_id, g.user.id, _answers(started.questions), auto_submitted=auto)
        except ValidationError:
            flash(_("Some answers could not be read. Please try again."))
        except AttemptAlreadySubmittedError:
            return redirect(url_for("tests.result", kind="exam", attempt_id=attempt_id))
        else:
            if auto in AUTO_MESSAGES:
                flash(str(AUTO_MESSAGES[auto]))
            _flash_result(result)
            return redirect(url_for("tests.result", kind="exam", attempt_id=attempt_id))
    return render_template("tests/take.html", kind="exam", title=started.exam.title, started=started, questions=started.questions,
                           bodies=_rendered(started.questions), action=url_for("tests.take_exam", attempt_id=attempt_id),
                           deadline=started.deadline, back=url_for("tests.exam", exam_id=started.exam.id),
                           event_url=url_for("tests.exam_event", attempt_id=attempt_id),
                           live_urls=live_urls("tests", attempt_id, photos=started.exam.photo_wall))


AUTO_MESSAGES = {
    "left": _l("Your exam was submitted automatically because you left it."),
    "back": _l("Your exam was submitted automatically because you went back out of it."),
    "fullscreen": _l("Your exam was submitted automatically because you left full screen."),
    "lecturer": _l("Your lecturer ended your exam. It was graded on the answers saved until then."),
}


def live_urls(endpoint: str, attempt_id: int, photos: bool = False) -> dict:
    """Where the exam page saves its answers, checks the time and sends its
    camera/mic, and its photos when the exam has the photo wall on (#88)."""
    from src.web.photos import PHOTO_SECONDS

    prefix = "tests.exam" if endpoint == "tests" else "join.guest"
    urls = {"save": url_for(f"{prefix}_save", attempt_id=attempt_id),
            "status": url_for(f"{prefix}_live", attempt_id=attempt_id),
            "av": url_for(f"{prefix}_av", attempt_id=attempt_id, session_id=0)}
    # photos: the photo wall (#88) when on, and the lecturer's close-up (#90) always
    urls["photo"] = url_for("photos.student_photo" if endpoint == "tests" else "photos.guest_photo", attempt_id=attempt_id)
    if photos:
        urls["photo_every"] = PHOTO_SECONDS
    return urls


@bp.post("/exams/attempts/<int:attempt_id>/save")
@roles_required("student")
def exam_save(attempt_id: int):
    """The exam page saves the answers so far, every few seconds."""
    return live_call(lambda: deps.attempts().save_exam_draft(attempt_id, g.user.id, request.form.to_dict(flat=False)))


@bp.get("/exams/attempts/<int:attempt_id>/live")
@roles_required("student")
def exam_live(attempt_id: int):
    """Time left by the server's clock, whether the attempt is still open, and live watching."""
    return live_call(lambda: deps.attempts().exam_live_status(attempt_id, g.user.id))


@bp.post("/exams/attempts/<int:attempt_id>/av/<int:session_id>")
@roles_required("student")
def exam_av(attempt_id: int, session_id: int):
    return live_av(attempt_id, session_id, g.user.id)


def live_call(run):
    try:
        return run()
    except (AttemptNotFoundError, AttemptNotYoursError):
        abort(404)
    except AttemptAlreadySubmittedError:
        return {"status": "submitted", "saved": False, "remaining": 0}, 409


def live_av(attempt_id: int, session_id: int, student_id: int | None, guest_id: int | None = None):
    """The exam page sends its connection description (action=offer, sdp) or says
    it could not turn the camera/mic on (action=fail, note)."""
    from src.attempt.service.ExamLiveService import ExamLiveService

    live = ExamLiveService(deps.db())
    try:
        if request.form.get("action") == "offer":
            live.offer(attempt_id, session_id, student_id, request.form.get("sdp", ""), guest_id=guest_id)
        else:
            live.fail(attempt_id, session_id, student_id, request.form.get("note", ""), guest_id=guest_id)
    except (AttemptNotFoundError, AttemptNotYoursError):
        abort(404)
    except ServiceError as exc:
        return {"error": str(exc)}, 409
    return {"ok": True}


@bp.post("/exams/attempts/<int:attempt_id>/event")
@roles_required("student")
def exam_event(attempt_id: int):
    """The exam page reports what it saw (left the tab, left full screen…)."""
    return _log_event(lambda event: deps.attempts().log_exam_event(attempt_id, g.user.id, event))


def _log_event(log):
    try:
        count = log(request.form.get("event", ""))
    except ValueError:
        return {"error": "unknown event"}, 400
    except (AttemptNotFoundError, AttemptNotYoursError):
        abort(404)
    except AttemptAlreadySubmittedError:
        return {"error": "already submitted"}, 409
    return {"events": count}


def _may_take(exam) -> bool:
    """Exams of a course: anyone logged in (class list permitting). An exam on its
    own: only after joining with its code in this browser (and the code is on)."""
    if g.get("user") is None:
        return exam.course_id is not None
    if exam.join_mode == "list" and exam.join_code and not deps.exams().may_join(exam, g.user.email):
        return False
    if exam.course_id is None:
        return exam.join_enabled and exam.id in session.get("joined_exams", [])
    return True


# ================================================================== results
@bp.get("/results/<kind>/<int:attempt_id>")
@login_required
def result(kind: str, attempt_id: int):
    if kind not in ("exercise", "exam"):
        abort(404)
    svc = deps.attempts()
    try:
        attempt = svc.get_exercise_attempt(attempt_id) if kind == "exercise" else svc.get_exam_attempt(attempt_id)
    except AttemptNotFoundError:
        abort(404)
    if kind == "exercise":
        thing = deps.exercises().get(attempt.exercise_id)
        course = deps.course_or_404(deps.topics().get(thing.topic_id).course_id)
        back = url_for("tests.exercise", exercise_id=thing.id)
        show_review = True
    else:
        thing = deps.exams().get(attempt.exam_id)
        course = deps.course_or_404(thing.course_id) if thing.course_id is not None else None
        back = url_for("tests.exam", exam_id=thing.id)
        closed = thing.kind == ExamKind.SYSTEM or (thing.closes_at is not None and thing.closes_at <= datetime.now(UTC))
        show_review = closed
    mine = g.user.id == attempt.student_id
    may_edit = deps.can_edit_course(course) if course else bool(g.is_admin or (kind == "exam" and thing.created_by == g.user.id))
    if not mine and not may_edit:
        abort(404)
    if attempt.status == AttemptStatus.IN_PROGRESS:
        return redirect(url_for("tests.take_exam", attempt_id=attempt_id) if kind == "exam"
                        else url_for("tests.take_exercise", exercise_id=thing.id))
    record = svc.read_record(kind, attempt_id) if (show_review or not mine) else ""
    return render_template("tests/result.html", kind=kind, attempt=attempt, thing=thing, course=course, back=back,
                           review=render(strip_marker(record)) if record else None, show_review=show_review or not mine)
