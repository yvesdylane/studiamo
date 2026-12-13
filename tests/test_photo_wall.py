"""Photo wall (#88): during an exam with photos on, each exam page sends a
small camera photo; the exam's lecturers, supervisors and admins see the
newest of each on one page. Photos are private and deleted after the
retention time unless kept for review.

    uv run python -m tests.test_photo_wall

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
from pathlib import Path

import sqlalchemy as sa

from tests.harness import Checks
from tests.test_web_auth import DOMAIN, FakeMailer, token

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 2000 + b"\xff\xd9"


def main() -> int:
    os.environ["MARKDOWN_DIR"] = tempfile.mkdtemp(prefix="studiamo-md-")
    os.environ["MEDIA_DIR"] = media = tempfile.mkdtemp(prefix="studiamo-media-")
    from src.app import create_app
    from src.question.dto.QuestionDto import QuestionCreate
    from src.question.service.QuestionService import QuestionService
    from src.user.dto.UserDto import UserCreate, UserRolesUpdate
    from src.user.models.User import UserRole
    from src.user.service.UserService import UserService
    from src.web import photos as photo_mod
    from src.web.studio_tests import to_local

    app = create_app()
    app.config["RATE_LIMITS"] = 0
    app.extensions["mailer"] = FakeMailer()
    db = app.extensions["db"]
    users, qs = UserService(db), QuestionService(db)
    t = Checks()
    run = uuid.uuid4().hex[:6]
    pw = "correct-horse-9"
    pdir = Path(media) / "photos"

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

    def send(c, aid, tk, data=JPEG):
        return c.post(f"/exams/attempts/{aid}/photo", data={"csrf_token": tk, "photo": (io.BytesIO(data), "p.jpg")},
                      content_type="multipart/form-data")

    def rows(aid):
        return db.fetch_all("select * from exam_photos where attempt_id = :a order by taken_at", {"a": aid})

    def age_photos(aid, seconds):
        db.execute(sa.text("update exam_photos set taken_at = taken_at - make_interval(secs => :s) where attempt_id = :a"),
                   {"s": seconds, "a": aid})

    try:
        lec_user = account("Lena Lecturer", True)
        lec = login(lec_user)
        other_lec = login(account("Otto Other", True))
        q = qs.create(QuestionCreate(type="mcq", body_md=f"Pick {run}", points=1, options=[
            {"label": "Right", "is_correct": True}, {"label": "Wrong", "is_correct": False}]), author_id=lec_user.id)
        tok = token(lec, "/studio/")
        now = datetime.now(UTC)
        r = lec.post("/studio/exams/new", data={"csrf_token": tok, "kind": "scheduled", "title": f"Photos {run}",
                                                "opens_at": to_local(now - timedelta(hours=1)), "closes_at": to_local(now + timedelta(hours=2)),
                                                "duration_minutes": "30", "question_ids": [str(q.id)]})
        exam_id = int(re.search(r"/studio/exams/(\d+)", r.headers["Location"]).group(1))
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "publish"})
        join = {"csrf_token": tok, "action": "join", "join_enabled": "on", "join_mode": "anyone", "guest_results": "graded"}
        lec.post(f"/studio/exams/{exam_id}", data=join)
        code = db.fetch_one("select join_code from exams where id = :x", {"x": exam_id})["join_code"]

        def sitting(name):
            c = login(account(name))
            c.post("/join", data={"csrf_token": token(c, "/join"), "code": code})
            r = c.post(f"/exams/{exam_id}/start", data={"csrf_token": token(c, f"/exams/{exam_id}")})
            aid = int(re.search(r"/exams/attempts/(\d+)", r.headers["Location"]).group(1))
            return c, aid, token(c, f"/exams/attempts/{aid}")

        t.section("off by default")
        c, aid, tk = sitting("Sam Student")
        t.check("the exam page sends no photos by itself", "data-photo-every" not in c.get(f"/exams/attempts/{aid}").get_data(as_text=True))
        t.check("a photo is refused", send(c, aid, tk).status_code == 403)

        t.section("switched on")
        lec.post(f"/studio/exams/{exam_id}", data={**join, "photo_wall": "on"})
        t.check("the setting is saved", db.fetch_one("select photo_wall from exams where id = :x", {"x": exam_id})["photo_wall"])
        t.check("the lecturer gets a link to the wall", "/wall" in lec.get(f"/studio/exams/{exam_id}").get_data(as_text=True))
        lobby = login(account("Lola Lobby"))
        lobby.post("/join", data={"csrf_token": token(lobby, "/join"), "code": code})
        t.check("students are told on the exam's page", "small photo every few seconds" in lobby.get(f"/exams/{exam_id}").get_data(as_text=True))
        page = c.get(f"/exams/attempts/{aid}").get_data(as_text=True)
        t.check("the exam page sends photos, and says so", "data-photo-every" in page and "small photo every" in page)

        t.section("sending")
        t.check("not a JPEG: refused", send(c, aid, tk, b"\x89PNG\r\n\x1a\n" + b"0" * 100).status_code == 415)
        t.check("too big: refused", send(c, aid, tk, b"\xff\xd8\xff" + b"0" * (photo_mod.MAX_BYTES + 10)).status_code == 413)
        r = send(c, aid, tk)
        t.check("a JPEG: stored", r.status_code == 200 and len(rows(aid)) == 1, r.get_data(as_text=True))
        first = rows(aid)[0]
        t.check("…in the photos folder, under a random name", (pdir / first["file_name"]).exists() and len(first["file_name"]) > 20)
        t.check("again within 8 s: refused", send(c, aid, tk).status_code == 429)
        c2, aid2, tk2 = sitting("Mia Other")
        t.check("for someone else's attempt: 404", send(c2, aid, tk2).status_code == 404)
        anon = app.test_client()
        r = anon.post(f"/exams/attempts/{aid}/photo", data={"csrf_token": token(anon, "/login"), "photo": (io.BytesIO(JPEG), "p.jpg")},
                      content_type="multipart/form-data")
        t.check("…and to someone not logged in", r.status_code in (302, 401, 403, 404) and len(rows(aid)) == 1, r.status_code)

        t.section("history: one kept every 2 minutes, the newest replaced")
        age_photos(aid, 10)
        send(c, aid, tk)
        r1 = rows(aid)
        t.check("the first is kept, the second stored", len(r1) == 2 and r1[0]["kept"] and not r1[1]["kept"])
        age_photos(aid, 10)
        send(c, aid, tk)
        r2 = rows(aid)
        t.check("a third replaces the second", len(r2) == 2 and r2[1]["file_name"] != r1[1]["file_name"])
        t.check("…and its file is deleted", not (pdir / r1[1]["file_name"]).exists())
        age_photos(aid, 130)
        send(c, aid, tk)
        t.check("2 minutes later, a new one is kept", [r["kept"] for r in rows(aid)] == [True, True])

        t.section("the wall")
        page = lec.get(f"/studio/exams/{exam_id}/wall")
        html = page.get_data(as_text=True)
        t.check("the lecturer opens it", page.status_code == 200 and "Sam Student" in html and "Mia Other" in html)
        t.check("…with a close-up on click", 'data-watch="photos"' in html and "exam-watch.js" in html)
        tiles = {x["name"]: x for x in lec.get(f"/studio/exams/{exam_id}/wall?data=1").get_json()["tiles"]}
        t.check("Sam's tile has a fresh photo", tiles["Sam Student"]["photo"] and not tiles["Sam Student"]["stale"], tiles)
        t.check("Mia (no photo) is red", tiles["Mia Other"]["stale"] and tiles["Mia Other"]["photo"] is None)
        c2.post(f"/exams/attempts/{aid2}/event", data={"csrf_token": tk2, "event": "left_window"})
        tiles = {x["name"]: x for x in lec.get(f"/studio/exams/{exam_id}/wall?data=1").get_json()["tiles"]}
        t.check("leaving the exam shows on the tile", tiles["Mia Other"]["left"] == 1)
        photo_url = tiles["Sam Student"]["photo"]
        r = lec.get(photo_url)
        t.check("the lecturer sees the photo", r.status_code == 200 and r.mimetype == "image/jpeg" and "no-store" in r.headers["Cache-Control"])
        t.check("another lecturer: 404", other_lec.get(photo_url).status_code == 404 and other_lec.get(f"/studio/exams/{exam_id}/wall").status_code == 404)
        t.check("the student: 404", c.get(photo_url).status_code == 404)
        t.check("a photo of another exam's url: 404", lec.get(photo_url.replace(f"/exams/{exam_id}/", f"/exams/{exam_id + 100000}/")).status_code == 404)

        t.section("after the exam")
        c.post(f"/exams/attempts/{aid}", data={"csrf_token": tk, f"q{q.id}": str(q.options[0].id)})
        age_photos(aid, 20)
        t.check("no photos once submitted", send(c, aid, tk).status_code == 409)
        t.check("the wall drops the student", "Sam Student" not in [x["name"] for x in lec.get(f"/studio/exams/{exam_id}/wall?data=1").get_json()["tiles"]])
        res = lec.get(f"/studio/exams/{exam_id}/results").get_data(as_text=True)
        t.check("the results link to the photos", f"/attempts/{aid}/photos" in res and "Photo wall" in res)
        hist = lec.get(f"/studio/exams/{exam_id}/attempts/{aid}/photos").get_data(as_text=True)
        t.check("the history shows the kept photos", hist.count("<img") == len(rows(aid)) == 2, hist.count("<img"))

        t.section("deleted after the retention time")

        def purge():
            with app.app_context():
                return photo_mod.purge(force=True)

        files = [r["file_name"] for r in rows(aid)]
        db.execute(sa.text("update exam_attempts set submitted_at = now() - interval '31 days' where id = :a"), {"a": aid})
        lec.post(f"/studio/exams/{exam_id}/attempts/{aid}/photos", data={"csrf_token": token(lec, f"/studio/exams/{exam_id}/attempts/{aid}/photos"), "keep": "on"})
        purge()
        t.check("kept for review: not deleted", len(rows(aid)) == 2)
        lec.post(f"/studio/exams/{exam_id}/attempts/{aid}/photos", data={"csrf_token": token(lec, f"/studio/exams/{exam_id}/attempts/{aid}/photos"), "keep": "off"})
        purge()
        t.check("otherwise deleted after 30 days", rows(aid) == [])
        t.check("…with their files", not any((pdir / f).exists() for f in files))
        stray = pdir / "leftover-from-a-deleted-exam.jpg"
        stray.write_bytes(JPEG)
        os.utime(stray, (0, 0))
        purge()
        t.check("files with no row are swept", not stray.exists())
    finally:
        d = {"d": f"%@{DOMAIN}"}
        db.execute(sa.text("delete from exams where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from questions where author_id in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from users where email like :d"), d)
    return t.summary()


if __name__ == "__main__":
    raise SystemExit(main())
