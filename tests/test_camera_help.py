"""Camera access help (#86): a "Test my camera" step before the exam, the help
box on the exam's allow step and on the entry check, and the exact reason the
camera did not start, reported to the lecturer in words.

    uv run python -m tests.test_camera_help

Runs against the database in DATABASE_URL; accounts use @studiamo-test.example
and are deleted at the end.
"""

from __future__ import annotations

import os
import pathlib
import re
import tempfile
import uuid
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa

from tests.harness import Checks
from tests.test_web_auth import DOMAIN, FakeMailer, token

REASONS = ["av_blocked", "av_no_device", "av_in_use", "av_in_app", "av_unsupported"]


def main() -> int:
    os.environ["MARKDOWN_DIR"] = tempfile.mkdtemp(prefix="studiamo-md-")
    from src.app import create_app
    from src.question.dto.QuestionDto import QuestionCreate
    from src.question.service.QuestionService import QuestionService
    from src.user.dto.UserDto import UserCreate, UserRolesUpdate
    from src.user.models.User import UserRole
    from src.user.service.UserService import UserService
    from src.web.js_strings import JS_STRINGS
    from src.web.studio_tests import EVENT_WORDS, to_local

    app = create_app()
    app.config["RATE_LIMITS"] = 0
    app.extensions["mailer"] = FakeMailer()
    db = app.extensions["db"]
    users, qs = UserService(db), QuestionService(db)
    t = Checks()
    run = uuid.uuid4().hex[:6]
    pw = "correct-horse-9"

    def account(name, lecturer=False):
        u = users.create(UserCreate(name=name, email=f"{name.lower().replace(' ', '')}-{run}@{DOMAIN}", password=pw, accepted_terms=True))
        users.mark_email_verified(u.id, u.email)
        if lecturer:
            users.set_roles(u.id, UserRolesUpdate(roles=[UserRole.STUDENT, UserRole.LECTURER]))
        return users.get(u.id)

    def login(user):
        c = app.test_client()
        c.post("/login", data={"csrf_token": token(c, "/login"), "email": user.email, "password": pw})
        return c

    try:
        t.section("the browser script")
        js = pathlib.Path("src/static/js/cam-check.js").read_text()
        for reason in ["in_app", "unsupported", "blocked", "denied", "no_device", "in_use", "failed"]:
            t.check(f"knows the reason {reason}", f'"{reason}"' in js or f"{reason}:" in js)
        t.check("spots WhatsApp/Facebook/Instagram browsers", all(x in js for x in ["WhatsApp", "FBAN", "Instagram", "; wv\\)"]))
        texts = re.findall(r'\bt\("((?:[^"\\]|\\.)*)"', js)
        t.check("every help text is translatable", texts and all(s in JS_STRINGS for s in texts),
                [s for s in texts if s not in JS_STRINGS])
        t.check("exam-live.js uses it", "window.camCheck" in pathlib.Path("src/static/js/exam-live.js").read_text())
        t.check("entry-check.js uses it", "window.camCheck" in pathlib.Path("src/static/js/entry-check.js").read_text())
        ec = pathlib.Path("src/templates/tests/entry_check.html").read_text()
        t.check("the entry check page loads it and has a help box", "cam-check.js" in ec and 'id="ec-help"' in ec)

        lec_user = account("Lena Lecturer", True)
        lec = login(lec_user)
        q = qs.create(QuestionCreate(type="mcq", body_md=f"Pick {run}", points=1, options=[
            {"label": "Right", "is_correct": True}, {"label": "Wrong", "is_correct": False}]), author_id=lec_user.id)
        tok = token(lec, "/studio/")
        now = datetime.now(UTC)
        r = lec.post("/studio/exams/new", data={"csrf_token": tok, "kind": "scheduled", "title": f"Camera {run}",
                                                "opens_at": to_local(now - timedelta(hours=1)), "closes_at": to_local(now + timedelta(hours=2)),
                                                "duration_minutes": "30", "question_ids": [str(q.id)]})
        exam_id = int(re.search(r"/studio/exams/(\d+)", r.headers["Location"]).group(1))
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "publish"})
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "join", "join_enabled": "on", "join_mode": "anyone", "guest_results": "graded"})
        code = db.fetch_all("select join_code from exams where id = :x", {"x": exam_id})[0]["join_code"]

        t.section("before starting")
        c = login(account("Sam Student"))
        c.post("/join", data={"csrf_token": token(c, "/join"), "code": code})
        page = c.get(f"/exams/{exam_id}").get_data(as_text=True)
        t.check("the exam page offers TEST MY CAMERA", "data-cam-test" in page and "cam-check.js" in page)
        t.check("…and says nothing is sent", "nothing is recorded or sent" in page)
        t.check("the guest exam page includes it too", 'include "partials/cam_test.html"' in pathlib.Path("src/templates/join/exam.html").read_text())

        t.section("during the exam")
        r = c.post(f"/exams/{exam_id}/start", data={"csrf_token": token(c, f"/exams/{exam_id}")})
        aid = int(re.search(r"/exams/attempts/(\d+)", r.headers["Location"]).group(1))
        page = c.get(f"/exams/attempts/{aid}").get_data(as_text=True)
        t.check("the allow step has a help box", "data-av-help" in page)
        t.check("cam-check.js loads before exam-live.js", 0 < page.find("cam-check.js") < page.find("exam-live.js"))
        tk = token(c, f"/exams/attempts/{aid}")
        for ev in REASONS:
            r = c.post(f"/exams/attempts/{aid}/event", data={"csrf_token": tk, "event": ev})
            t.check(f"{ev} is accepted", r.status_code == 200, r.get_data(as_text=True))
            t.check(f"{ev} has words for the lecturer", ev in EVENT_WORDS)
        t.check("an unknown event is still refused",
                c.post(f"/exams/attempts/{aid}/event", data={"csrf_token": tk, "event": "av_nonsense"}).status_code == 400)
        c.post(f"/exams/attempts/{aid}", data={"csrf_token": tk, f"q{q.id}": str(q.options[0].id)})
        res = lec.get(f"/studio/exams/{exam_id}/results").get_data(as_text=True)
        t.check("the lecturer reads the reason in words", "camera blocked in the browser" in res and "inside WhatsApp/Facebook" in res)
        t.check("a blocked camera flags the attempt", ">CHECK</span>" in res)
    finally:
        d = {"d": f"%@{DOMAIN}"}
        db.execute(sa.text("delete from exams where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from questions where author_id in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from users where email like :d"), d)
    return t.summary()


if __name__ == "__main__":
    raise SystemExit(main())
