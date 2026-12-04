"""Entry check before an exam whose lecturer switched it on (exams.entry_check).

The person tests their camera and microphone, then films their room for
ROOM_SECONDS (static/js/entry-check.js records it in the browser) and sends the
video. The lecturer watches it in the exam's waiting room and lets them in, or
refuses with a reason; the person's page asks every few seconds and shows the
Start button once they are let in. Starting is refused until then.

    /exams/<id>/check              logged-in students (GET page, POST video)
    /exams/<id>/check/status       JSON {status, note}
    /join/check, /join/check/status  the same for a guest (join.py's session)
    /studio/exams/<id>/checks      the lecturer's waiting room
    /studio/exams/<id>/checks/<c>  POST approve / refuse
    /studio/exams/<id>/checks/<c>/video   the room video (lecturer and admins only)

Videos are WebM or MP4 (recognised by their first bytes), at most MAX_BYTES,
kept in MEDIA_DIR/checks with a random name, and never served to anyone else.
A video sent again replaces the old one.
"""

from __future__ import annotations

import secrets
from pathlib import Path

from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, send_from_directory, url_for
from flask_babel import gettext as _

from src.base.ServiceErrors import ServiceError
from src.exam.service.EntryCheckService import EntryCheckError
from src.web import deps
from src.web.media import media_dir
from src.web.security import login_required, roles_required

bp = Blueprint("entry_check", __name__)

ROOM_SECONDS = 20
MAX_BYTES = 40 * 1024 * 1024
MIMES = {"webm": "video/webm", "mp4": "video/mp4"}


def checks_dir() -> Path:
    path = media_dir() / "checks"
    path.mkdir(parents=True, exist_ok=True)
    return path


def sniff_video(head: bytes) -> str | None:
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "webm"
    if head[4:8] == b"ftyp":
        return "mp4"
    return None


def _remove(name: str | None) -> None:
    if name:
        (checks_dir() / name).unlink(missing_ok=True)


def needs_check(exam, *, student_id: int | None = None, guest_id: int | None = None) -> bool:
    """True while this person must still be let in by the lecturer."""
    return bool(exam.entry_check) and not deps.entry_checks().is_approved(exam.id, student_id=student_id, guest_id=guest_id)


def _status(check) -> dict:
    if check is None:
        return {"status": "none", "note": None}
    return {"status": check.status, "note": check.note}


def _receive(exam, *, student_id: int | None = None, guest_id: int | None = None):
    """Store the posted video and send the check. JSON for entry-check.js."""
    f = request.files.get("video")
    if f is None:
        return jsonify(error=_("No video was sent.")), 400
    data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        return jsonify(error=_("The video is too big. Record it again, a little shorter.")), 413
    ext = sniff_video(data[:16])
    if ext is None:
        return jsonify(error=_("This video could not be read. Try another browser.")), 415
    name = f"{secrets.token_urlsafe(16)}.{ext}"
    (checks_dir() / name).write_bytes(data)
    try:
        check, old = deps.entry_checks().submit(exam.id, name, camera_ok=request.form.get("camera_ok") == "1",
                                                mic_ok=request.form.get("mic_ok") == "1",
                                                student_id=student_id, guest_id=guest_id)
    except EntryCheckError as exc:
        _remove(name)
        return jsonify(error=str(exc)), 409
    _remove(old)
    return jsonify(_status(check))


def render_check(exam, check, *, upload_url: str, status_url: str, next_url: str, back_url: str):
    return render_template("tests/entry_check.html", exam=exam, check=check, upload_url=upload_url,
                           status_url=status_url, next_url=next_url, back_url=back_url, seconds=ROOM_SECONDS)


# ---------------------------------------------------- logged-in students
def _student_exam(exam_id: int):
    from src.web.tests import _may_take

    try:
        exam = deps.exams().get(exam_id)
    except ServiceError:
        abort(404)
    if not exam.published or not _may_take(exam):
        abort(404)
    return exam


@bp.get("/exams/<int:exam_id>/check")
@roles_required("student")
def student_check(exam_id: int):
    exam = _student_exam(exam_id)
    if not exam.entry_check:
        return redirect(url_for("tests.exam", exam_id=exam_id))
    return render_check(exam, deps.entry_checks().get_for(exam_id, student_id=g.user.id),
                        upload_url=url_for("entry_check.student_upload", exam_id=exam_id),
                        status_url=url_for("entry_check.student_status", exam_id=exam_id),
                        next_url=url_for("tests.exam", exam_id=exam_id), back_url=url_for("tests.exam", exam_id=exam_id))


@bp.post("/exams/<int:exam_id>/check")
@roles_required("student")
def student_upload(exam_id: int):
    exam = _student_exam(exam_id)
    if not exam.entry_check:
        abort(404)
    return _receive(exam, student_id=g.user.id)


@bp.get("/exams/<int:exam_id>/check/status")
@roles_required("student")
def student_status(exam_id: int):
    _student_exam(exam_id)
    return jsonify(_status(deps.entry_checks().get_for(exam_id, student_id=g.user.id)))


# ----------------------------------------------------------------- guests
def _guest():
    from src.web.join import _guest_exam

    guest, exam = _guest_exam()
    if guest is None or not exam.entry_check:
        abort(404)
    return guest, exam


@bp.get("/join/check")
def guest_check():
    from src.web.join import _guest_exam

    guest, exam = _guest_exam()
    if guest is None:
        return redirect(url_for("join.join"))
    if not exam.entry_check:
        return redirect(url_for("join.guest_exam"))
    return render_check(exam, deps.entry_checks().get_for(exam.id, guest_id=guest.id),
                        upload_url=url_for("entry_check.guest_upload"), status_url=url_for("entry_check.guest_status"),
                        next_url=url_for("join.guest_exam"), back_url=url_for("join.join"))


@bp.post("/join/check")
def guest_upload():
    guest, exam = _guest()
    return _receive(exam, guest_id=guest.id)


@bp.get("/join/check/status")
def guest_status():
    guest, exam = _guest()
    return jsonify(_status(deps.entry_checks().get_for(exam.id, guest_id=guest.id)))


# ------------------------------------------------- the lecturer's waiting room
def _lecturer_exam(exam_id: int):
    """The exam's lecturers, admins and the supervisors they added; 404 for anyone else."""
    from src.web.studio_tests import _supervised_exam

    exam, course, _manages = _supervised_exam(exam_id)
    return exam, course


@bp.get("/studio/exams/<int:exam_id>/checks")
@login_required
def waiting_room(exam_id: int):
    from src.web.studio_tests import _supervised_exam

    exam, course, manages = _supervised_exam(exam_id)
    checks = deps.entry_checks().list_for_exam(exam_id)
    if request.args.get("count"):
        return jsonify(waiting=sum(1 for c in checks if c.status == "pending"),
                       latest=max((c.submitted_at.isoformat() for c in checks), default=""))
    return render_template("studio/entry_checks.html", exam=exam, course=course, checks=checks, manages=manages,
                           waiting=[c for c in checks if c.status == "pending"],
                           decided=[c for c in checks if c.status != "pending"])


@bp.post("/studio/exams/<int:exam_id>/checks/<int:check_id>")
@login_required
def decide(exam_id: int, check_id: int):
    _lecturer_exam(exam_id)
    approve = request.form.get("action") == "approve"
    try:
        check = deps.entry_checks().decide(check_id, exam_id, approve=approve, by=g.user.id, note=request.form.get("note", ""))
    except EntryCheckError as exc:
        flash(str(exc))
    except ServiceError:
        abort(404)
    else:
        flash(_("%(name)s can start the exam.", name=check.name) if approve else _("%(name)s was refused.", name=check.name))
    return redirect(url_for("entry_check.waiting_room", exam_id=exam_id))


@bp.get("/studio/exams/<int:exam_id>/checks/<int:check_id>/video")
@login_required
def video(exam_id: int, check_id: int):
    _lecturer_exam(exam_id)
    try:
        check = deps.entry_checks().get(check_id)
    except ServiceError:
        abort(404)
    if check.exam_id != exam_id or not check.video_name:
        abort(404)
    ext = check.video_name.rsplit(".", 1)[-1]
    resp = send_from_directory(checks_dir(), check.video_name, mimetype=MIMES.get(ext, "application/octet-stream"),
                               conditional=True, max_age=0)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "private, no-store"
    return resp
