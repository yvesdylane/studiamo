"""Close-up over HTTPS (#90): while a lecturer has a student's close-up open,
the student's exam page sends a photo every second through the server, so it
works on mobile data and school Wi-Fi where live video cannot connect.

    uv run python -m tests.test_closeup

Runs against the database in DATABASE_URL; accounts use @studiamo-test.example
and are deleted at the end.
"""

from __future__ import annotations

import io
import os
import re
import tempfile
import uuid
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa

from tests.harness import Checks
from tests.test_web_auth import DOMAIN, FakeMailer, token

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 2000 + b"\xff\xd9"


def main() -> int:
    os.environ["MARKDOWN_DIR"] = tempfile.mkdtemp(prefix="studiamo-md-")
    os.environ["MEDIA_DIR"] = tempfile.mkdtemp(prefix="studiamo-media-")
    from src.app import create_app
    from src.question.dto.QuestionDto import QuestionCreate
    from src.question.service.QuestionService import QuestionService
    from src.user.dto.UserDto import UserCreate, UserRolesUpdate
    from src.user.models.User import UserRole
    from src.user.service.UserService import UserService
    from src.web.studio_tests import to_local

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
        lec_user = account("Lena Lecturer", True)
        lec = login(lec_user)
        other = login(account("Otto Other", True))
        q = qs.create(QuestionCreate(type="mcq", body_md=f"Pick {run}", points=1, options=[
            {"label": "Right", "is_correct": True}, {"label": "Wrong", "is_correct": False}]), author_id=lec_user.id)
        tok = token(lec, "/studio/")
        now = datetime.now(UTC)
        r = lec.post("/studio/exams/new", data={"csrf_token": tok, "kind": "scheduled", "title": f"Closeup {run}",
                                                "opens_at": to_local(now - timedelta(hours=1)), "closes_at": to_local(now + timedelta(hours=2)),
                                                "duration_minutes": "30", "question_ids": [str(q.id)]})
        exam_id = int(re.search(r"/studio/exams/(\d+)", r.headers["Location"]).group(1))
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "publish"})
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "join", "join_enabled": "on", "join_mode": "anyone", "guest_results": "graded"})
        code = db.fetch_one("select join_code from exams where id = :x", {"x": exam_id})["join_code"]
        c = login(account("Sam Student"))
        c.post("/join", data={"csrf_token": token(c, "/join"), "code": code})
        r = c.post(f"/exams/{exam_id}/start", data={"csrf_token": token(c, f"/exams/{exam_id}")})
        aid = int(re.search(r"/exams/attempts/(\d+)", r.headers["Location"]).group(1))
        tk = token(c, f"/exams/attempts/{aid}")
        focus_url = f"/studio/exams/{exam_id}/attempts/{aid}/focus"
        ltk = token(lec, f"/studio/exams/{exam_id}/results")

        def send():
            return c.post(f"/exams/attempts/{aid}/photo", data={"csrf_token": tk, "photo": (io.BytesIO(JPEG), "p.jpg")},
                          content_type="multipart/form-data")

        def focused():
            return c.get(f"/exams/attempts/{aid}/live").get_json()["focus"]

        def older(seconds):
            db.execute(sa.text("update exam_photos set taken_at = taken_at - make_interval(secs => :s) where attempt_id = :a"), {"s": seconds, "a": aid})

        t.section("without a close-up (photo wall off)")
        page = c.get(f"/exams/attempts/{aid}").get_data(as_text=True)
        t.check("the exam page knows where to send photos, but sends none by itself", "data-photo=" in page and "data-photo-every" not in page)
        t.check("the page is not asked for photos", focused() is False)
        t.check("a photo is refused", send().status_code == 403)

        t.section("the lecturer opens a close-up")
        res = lec.get(f"/studio/exams/{exam_id}/results").get_data(as_text=True)
        t.check("the results page has CLOSE-UP", 'data-watch="photos"' in res and "/focus" in res)
        d = lec.post(focus_url, data={"csrf_token": ltk}).get_json()
        t.check("no photo yet", d["status"] == "in_progress" and d["photo"] is None, d)
        t.check("the exam page is asked for photos", focused() is True)
        t.check("a photo is accepted", send().status_code == 200)
        t.check("…not two in the same second", send().status_code == 429)
        older(1)
        t.check("…one a second is fine", send().status_code == 200)
        d = lec.post(focus_url, data={"csrf_token": ltk}).get_json()
        t.check("the lecturer gets the newest photo", d["photo"] and d["age"] is not None and d["age"] <= 2, d)
        t.check("…and can open it", lec.get(d["photo"]).status_code == 200)
        t.check("another lecturer cannot open a close-up", other.post(focus_url, data={"csrf_token": token(other, "/studio/")}).status_code == 404)
        t.check("the student cannot either", c.post(focus_url, data={"csrf_token": tk}).status_code == 404)
        t.check("the wall's tiles open close-ups", 'data-watch="photos"' in open("src/templates/studio/photo_wall.html").read())

        t.section("closing it")
        lec.post(focus_url, data={"csrf_token": ltk, "action": "stop"})
        older(5)
        t.check("STOP: the exam page stops", focused() is False and send().status_code == 403)
        lec.post(focus_url, data={"csrf_token": ltk})
        db.execute(sa.text("update exam_attempts set focus_until = now() - interval '1 second' where id = :a"), {"a": aid})
        older(5)
        t.check("the lecturer's page closed (no more asking): it stops by itself", focused() is False and send().status_code == 403)

        t.section("after the exam")
        lec.post(focus_url, data={"csrf_token": ltk})
        c.post(f"/exams/attempts/{aid}", data={"csrf_token": tk, f"q{q.id}": str(q.options[0].id)})
        d = lec.post(focus_url, data={"csrf_token": ltk}).get_json()
        t.check("the close-up says it is over", d["status"] != "in_progress" and d["photo"] is None, d)
        older(5)
        t.check("no photos once submitted", send().status_code == 409)
    finally:
        d = {"d": f"%@{DOMAIN}"}
        db.execute(sa.text("delete from exams where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from questions where author_id in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from users where email like :d"), d)
    return t.summary()


if __name__ == "__main__":
    raise SystemExit(main())
