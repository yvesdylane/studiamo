"""Photo wall (#88): see every student's camera at once during an exam.

When the lecturer switches photos on for an exam (join settings), the exam
page (static/js/exam-live.js) sends a small JPEG from the student's camera
every PHOTO_SECONDS. The exam's lecturers, supervisors and admins see the
newest one of each student on the wall, which refreshes by itself; a tile
opens the live view (exam-watch.js) for that student.

    POST /exams/attempts/<a>/photo                 the student's exam page
    POST /join/attempt/<a>/photo                   a guest's exam page
    GET  /studio/exams/<e>/wall                    the wall (?data=1: JSON for the refresh)
    GET  /studio/exams/<e>/photos/<p>              one photo
    GET  /studio/exams/<e>/attempts/<a>/photos     the photos kept for one attempt
    POST /studio/exams/<e>/attempts/<a>/photos     keep=on|off: keep past the retention time
    POST /studio/exams/<e>/attempts/<a>/focus      close-up (#90): keeps it open, returns the newest photo
                                                   (action=stop closes it)

Photos are JPEG only (first bytes), at most MAX_BYTES, stored under
MEDIA_DIR/photos with a random name and never served to anyone else. They are
deleted PHOTO_RETENTION_DAYS (default 30) after the attempt, unless kept; the
clean-up runs at most once an hour, from these routes.
"""

from __future__ import annotations

import os
import secrets
import threading
import time
from pathlib import Path

from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, send_from_directory, url_for
from flask_babel import gettext as _

from src.attempt.service.AttemptErrors import AttemptAlreadySubmittedError, AttemptNotFoundError, AttemptNotYoursError
from src.attempt.service.ExamPhotoService import ExamPhotoService, PhotosOffError, PhotoTooSoonError
from src.web import deps
from src.web.media import media_dir
from src.web.security import roles_required

bp = Blueprint("photos", __name__)

PHOTO_SECONDS = 12      # how often the exam page sends one (exam-live.js reads data-photo-every)
STALE_SECONDS = 40      # no photo for this long: the tile turns red
MAX_BYTES = 200 * 1024
LEAVING = ("left_window", "left_fullscreen", "page_closed", "back", "leave_link")

_purged = {"at": 0.0}
_purge_lock = threading.Lock()


def retention_days() -> int:
    try:
        return max(1, int(os.getenv("PHOTO_RETENTION_DAYS", "30")))
    except ValueError:
        return 30


def photos_dir() -> Path:
    path = media_dir() / "photos"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _service() -> ExamPhotoService:
    return ExamPhotoService(deps.db())


def _remove(names) -> None:
    for name in names:
        try:
            (photos_dir() / name).unlink(missing_ok=True)
        except OSError:
            pass


def purge(force: bool = False) -> int:
    """Delete photos past the retention time, and files with no row (an exam
    deleted with its photos). At most once an hour unless forced."""
    with _purge_lock:
        if not force and time.time() - _purged["at"] < 3600:
            return 0
        _purged["at"] = time.time()
    service = _service()
    names = service.purge(retention_days())
    _remove(names)
    old = [p.name for p in photos_dir().glob("*.jpg") if time.time() - p.stat().st_mtime > 86400]
    known = service.known(old)
    _remove([n for n in old if n not in known])
    return len(names)


# ------------------------------------------------------------- sending
def _receive(attempt_id: int, *, student_id: int | None = None, guest_id: int | None = None):
    service = _service()
    try:
        exam_id = service.check_sender(attempt_id, student_id=student_id, guest_id=guest_id)
    except (AttemptNotFoundError, AttemptNotYoursError):
        abort(404)
    except AttemptAlreadySubmittedError:
        return {"error": "submitted"}, 409
    except PhotosOffError:
        return {"error": "off"}, 403
    except PhotoTooSoonError:
        return {"error": "too soon"}, 429
    f = request.files.get("photo")
    data = f.read(MAX_BYTES + 1) if f else b""
    if len(data) > MAX_BYTES:
        return {"error": "too big"}, 413
    if not data.startswith(b"\xff\xd8\xff"):
        return {"error": "not a jpeg"}, 415
    name = f"{secrets.token_urlsafe(18)}.jpg"
    (photos_dir() / name).write_bytes(data)
    _remove(service.add(attempt_id, exam_id, name))
    purge()
    return {"ok": True}


@bp.post("/exams/attempts/<int:attempt_id>/photo")
@roles_required("student")
def student_photo(attempt_id: int):
    return _receive(attempt_id, student_id=g.user.id)


@bp.post("/join/attempt/<int:attempt_id>/photo")
def guest_photo(attempt_id: int):
    from src.web.join import _guest_exam

    guest, _unused = _guest_exam()
    if guest is None:
        abort(404)
    return _receive(attempt_id, guest_id=guest.id)


# ------------------------------------------------------------- watching
def _exam(exam_id: int):
    from src.web.studio_tests import _supervised_exam

    return _supervised_exam(exam_id)


def _who(attempt, names: dict, guests: dict) -> str:
    if attempt.guest_id is not None:
        if attempt.guest_id not in guests:
            from src.exam.service.GuestService import GuestService

            guests[attempt.guest_id] = GuestService(deps.db()).get(attempt.guest_id)
        return guests[attempt.guest_id].name
    if attempt.student_id not in names:
        try:
            names[attempt.student_id] = deps.users().get_public(attempt.student_id).name
        except Exception:  # noqa: BLE001  a deleted account
            names[attempt.student_id] = str(attempt.student_id)
    return names[attempt.student_id]


def tiles(exam_id: int) -> list[dict]:
    """One tile per attempt in progress: name, newest photo, how old it is, times they left."""
    from datetime import UTC, datetime

    newest = _service().newest(exam_id)
    now = datetime.now(UTC)
    names, guests, out = {}, {}, []
    for a in deps.attempts().list_attempts_for_exam(exam_id):
        if a.status.value != "in_progress":
            continue
        photo = newest.get(a.id)
        age = int((now - photo.taken_at).total_seconds()) if photo else None
        left = sum(1 for e in (a.integrity_events or []) if e.get("type") in LEAVING)
        out.append({"attempt": a.id, "name": _who(a, names, guests), "left": left, "age": age,
                    "stale": age is None or age > STALE_SECONDS,
                    "photo": url_for("photos.photo", exam_id=exam_id, photo_id=photo.id) if photo else None})
    out.sort(key=lambda t: (not t["stale"], t["name"].lower()))
    return out


@bp.get("/studio/exams/<int:exam_id>/wall")
def wall(exam_id: int):
    exam, course, manages = _exam(exam_id)
    purge()
    if request.args.get("data"):
        resp = jsonify(tiles=tiles(exam_id))
        resp.headers["Cache-Control"] = "private, no-store"
        return resp
    return render_template("studio/photo_wall.html", exam=exam, course=course, tiles=tiles(exam_id), manages=manages,
                           stale=STALE_SECONDS, every=PHOTO_SECONDS, days=retention_days())


@bp.get("/studio/exams/<int:exam_id>/photos/<int:photo_id>")
def photo(exam_id: int, photo_id: int):
    _exam(exam_id)
    row = _service().get(photo_id)
    if row is None or row.exam_id != exam_id:
        abort(404)
    resp = send_from_directory(photos_dir(), row.file_name, mimetype="image/jpeg", max_age=0)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@bp.route("/studio/exams/<int:exam_id>/attempts/<int:attempt_id>/photos", methods=["GET", "POST"])
def attempt_photos(exam_id: int, attempt_id: int):
    exam, course, manages = _exam(exam_id)
    try:
        attempt = deps.attempts().get_exam_attempt(attempt_id)
    except Exception:  # noqa: BLE001
        abort(404)
    if attempt.exam_id != exam_id:
        abort(404)
    service = _service()
    if request.method == "POST":
        if not manages:
            abort(404)
        keep = request.form.get("keep") == "on"
        service.set_keep(attempt_id, keep)
        flash(_("These photos are kept until you change it.") if keep
              else _("These photos will be deleted %(days)s days after the attempt.", days=retention_days()))
        return redirect(url_for("photos.attempt_photos", exam_id=exam_id, attempt_id=attempt_id))
    return render_template("studio/attempt_photos.html", exam=exam, course=course, attempt=attempt,
                           name=_who(attempt, {}, {}), photos=service.history(attempt_id), kept=service.kept(attempt_id),
                           manages=manages, days=retention_days())


@bp.post("/studio/exams/<int:exam_id>/attempts/<int:attempt_id>/focus")
def focus(exam_id: int, attempt_id: int):
    """Close-up over HTTPS (#90): the lecturer's page calls this every second
    while the close-up is open; the student's exam page then sends a photo
    every second. Works on any network where the site loads."""
    from datetime import UTC, datetime

    _exam(exam_id)
    try:
        attempt = deps.attempts().get_exam_attempt(attempt_id)
    except Exception:  # noqa: BLE001
        abort(404)
    if attempt.exam_id != exam_id:
        abort(404)
    service = _service()
    if request.form.get("action") == "stop":
        service.unfocus(attempt_id)
        return {"ok": True}
    if attempt.status.value != "in_progress":
        return {"status": attempt.status.value, "photo": None, "age": None}
    row = service.focus(attempt_id)
    resp = jsonify(status="in_progress", photo=url_for("photos.photo", exam_id=exam_id, photo_id=row.id) if row else None,
                   age=int((datetime.now(UTC) - row.taken_at).total_seconds()) if row else None)
    resp.headers["Cache-Control"] = "private, no-store"
    return resp
