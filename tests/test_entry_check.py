"""Entry check before an exam: the person sends a camera / mic result and a
video of their room, the lecturer lets them in or refuses with a reason, and
starting is refused until they are let in. Guests and logged-in students.

    uv run python -m tests.test_entry_check

Runs against the real database in .env. Accounts use @studiamo-test.example
and are deleted at the end with everything they made. Videos go to a temporary
MEDIA_DIR. Do not run it at the same time as another web test.
The browser side (static/js/entry-check.js) is not tested here.
"""

from __future__ import annotations

import io
import os
import re
import sys
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import sqlalchemy as sa

from tests.harness import Checks
from tests.test_web_auth import DOMAIN, FakeMailer, token

LINK_RE = re.compile(r"https?://[^/\s]+(/join/link/\S+)")
WEBM = b"\x1a\x45\xdf\xa3" + b"\x00" * 200


def main() -> int:
    os.environ["MARKDOWN_DIR"] = tempfile.mkdtemp(prefix="studiamo-md-")
    media = tempfile.mkdtemp(prefix="studiamo-media-")
    os.environ["MEDIA_DIR"] = media
    from src.app import create_app
    from src.user.dto.UserDto import UserCreate, UserRolesUpdate
    from src.user.models.User import UserRole
    from src.user.service.UserService import UserService
    from src.web.studio_tests import to_local

    app = create_app()
    mailer = FakeMailer()
    app.extensions["mailer"] = mailer
    db = app.extensions["db"]
    users = UserService(db)
    t = Checks()
    run = uuid.uuid4().hex[:6]
    pw = "correct-horse-9"
    videos = Path(media) / "checks"

    def account(name: str, *, lecturer: bool = False):
        u = users.create(UserCreate(name=name, email=f"{name.lower().replace(' ', '')}-{run}@{DOMAIN}", password=pw, accepted_terms=True))
        users.mark_email_verified(u.id, u.email)
        if lecturer:
            users.set_roles(u.id, UserRolesUpdate(roles=[UserRole.STUDENT, UserRole.LECTURER]))
        return users.get(u.id)

    def login(user):
        c = app.test_client()
        r = c.post("/login", data={"csrf_token": token(c, "/login"), "email": user.email, "password": pw})
        assert r.status_code == 302, (user.email, r.status_code)
        return c

    def upload(c, url: str, page: str, data: bytes = WEBM, mic: str = "1"):
        return c.post(url, data={"csrf_token": token(c, page), "camera_ok": "1", "mic_ok": mic,
                                 "video": (io.BytesIO(data), "room.webm")}, content_type="multipart/form-data")

    def check_row(**owner):
        col, value = next(iter(owner.items()))
        rows = db.fetch_all(f"select * from exam_entry_checks where exam_id = :x and {col} = :v", {"x": exam_id, "v": value})
        return rows[0] if rows else None

    try:
        lec_user, other_user, stu_user = account("Jo Lecturer", lecturer=True), account("Ola Other", lecturer=True), account("Sue Student")
        lec, other, stu = login(lec_user), login(other_user), login(stu_user)
        tok = token(lec, "/studio/")

        t.section("an exam with the entry check on")
        lec.post("/studio/questions/new", data={"csrf_token": tok, "type": "mcq", "body_md": f"1 + 1 = ? {run}", "points": "1",
                                                "opt_label": ["2", "3"], "opt_correct": ["0"], "add_to": "new-exam"})
        qid = db.fetch_all("select id from questions where body_md = :b", {"b": f"1 + 1 = ? {run}"})[0]["id"]
        now = datetime.now(UTC)
        r = lec.post("/studio/exams/new", data={"csrf_token": tok, "kind": "scheduled", "title": f"Checked {run}",
                                                "opens_at": to_local(now - timedelta(hours=1)), "closes_at": to_local(now + timedelta(hours=3)),
                                                "duration_minutes": "30", "question_ids": [str(qid)]})
        exam_id = int(re.search(r"/studio/exams/(\d+)", r.headers["Location"]).group(1))
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "publish"})
        page = lec.get(f"/studio/exams/{exam_id}").get_data(as_text=True)
        t.check("join settings offer the entry check", 'name="entry_check"' in page)
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "join", "join_enabled": "on", "join_mode": "anyone",
                                                   "guest_results": "graded", "entry_check": "on"})
        row = db.fetch_all("select join_code, entry_check from exams where id = :x", {"x": exam_id})[0]
        code = row["join_code"]
        t.check("entry check saved", row["entry_check"] is True)
        t.check("the editor links to the waiting room", f"/studio/exams/{exam_id}/checks" in lec.get(f"/studio/exams/{exam_id}").get_data(as_text=True))
        t.check("the join page shows the code boxes", 'id="code-boxes"' in app.test_client().get("/join").get_data(as_text=True))

        t.section("guest: link, then the check, then waiting")
        gmail = f"gil-{run}@{DOMAIN}"
        g = app.test_client()
        g.post("/join", data={"csrf_token": token(g, "/join"), "code": code, "name": "Gil Guest", "email": gmail})
        g.get(LINK_RE.search(mailer.to(gmail)[-1].text).group(1))
        r = g.get("/join/exam")
        t.check("the exam page sends them to the check", r.status_code == 302 and r.headers["Location"].endswith("/join/check"))
        page = g.get("/join/check").get_data(as_text=True)
        t.check("check page has the camera step and the script", "ec-start" in page and "entry-check.js" in page)
        r = g.post("/join/start", data={"csrf_token": token(g, "/join/check")})
        t.check("starting before the check is refused", r.status_code == 302 and r.headers["Location"].endswith("/join/check"))
        t.check("no attempt was made", not db.fetch_all("select 1 from exam_attempts where exam_id = :x", {"x": exam_id}))
        t.check("status before sending: none", g.get("/join/check/status").get_json()["status"] == "none")
        r = upload(g, "/join/check", "/join/check", b"not a video at all")
        t.check("a file that is not a video -> 415", r.status_code == 415)
        r = upload(g, "/join/check", "/join/check", mic="0")
        t.check("the video is sent -> pending", r.status_code == 200 and r.get_json()["status"] == "pending", r.get_data(as_text=True)[:200])
        guest_id = db.fetch_all("select id from exam_guests where email = :e", {"e": gmail})[0]["id"]
        first = check_row(guest_id=guest_id)
        t.check("stored: camera ok, mic not, the video on disk", first["camera_ok"] and not first["mic_ok"] and (videos / first["video_name"]).exists())
        t.check("still cannot start while pending", g.get("/join/exam").headers.get("Location", "").endswith("/join/check"))

        t.section("the lecturer's waiting room")
        page = lec.get(f"/studio/exams/{exam_id}/checks").get_data(as_text=True)
        t.check("lists the guest, with the microphone warning", "Gil Guest" in page and "HEARD NOTHING" in page)
        t.check("count for the page's poll", lec.get(f"/studio/exams/{exam_id}/checks?count=1").get_json()["waiting"] == 1)
        video_url = f"/studio/exams/{exam_id}/checks/{first['id']}/video"
        r = lec.get(video_url)
        t.check("the lecturer can watch the video", r.status_code == 200 and r.mimetype == "video/webm" and r.data == WEBM)
        t.check("another lecturer cannot (404)", other.get(video_url).status_code == 404)
        t.check("nor the guest", g.get(video_url).status_code in (302, 404))
        t.check("another lecturer cannot open the waiting room", other.get(f"/studio/exams/{exam_id}/checks").status_code == 404)
        decide = f"/studio/exams/{exam_id}/checks/{first['id']}"
        lec.post(decide, data={"csrf_token": tok, "action": "refuse", "note": ""})
        t.check("refusing needs a reason", check_row(guest_id=guest_id)["status"] == "pending")
        r = other.post(decide, data={"csrf_token": token(other, "/studio/"), "action": "approve"})
        t.check("another lecturer cannot decide (404)", r.status_code == 404 and check_row(guest_id=guest_id)["status"] == "pending")
        lec.post(decide, data={"csrf_token": tok, "action": "refuse", "note": "Show your desk"})
        status = g.get("/join/check/status").get_json()
        t.check("refused, the guest sees the reason", status == {"status": "refused", "note": "Show your desk"}, status)

        t.section("sent again, then let in")
        r = upload(g, "/join/check", "/join/check")
        again = check_row(guest_id=guest_id)
        t.check("sending again -> pending, the old video removed", r.get_json()["status"] == "pending"
                and not (videos / first["video_name"]).exists() and (videos / again["video_name"]).exists())
        t.check("the reason is cleared", again["note"] is None and again["mic_ok"])
        lec.post(decide, data={"csrf_token": tok, "action": "approve"})
        t.check("let in", g.get("/join/check/status").get_json()["status"] == "approved")
        t.check("the exam page opens now", g.get("/join/exam").status_code == 200)
        r = g.post("/join/start", data={"csrf_token": token(g, "/join/exam")})
        t.check("and the exam starts", r.status_code == 302 and "/join/attempt/" in r.headers["Location"])
        r = upload(g, "/join/check", "/join/check")
        t.check("no new video once let in (409)", r.status_code == 409)

        t.section("logged-in student")
        stu.post("/join", data={"csrf_token": token(stu, "/join"), "code": code})
        page = stu.get(f"/exams/{exam_id}").get_data(as_text=True)
        t.check("the exam page offers the check instead of Start", f"/exams/{exam_id}/check" in page and "START EXAM" not in page)
        r = stu.post(f"/exams/{exam_id}/start", data={"csrf_token": token(stu, f"/exams/{exam_id}")})
        t.check("starting is refused -> the check", r.status_code == 302 and r.headers["Location"].endswith(f"/exams/{exam_id}/check"))
        t.check("check page opens", stu.get(f"/exams/{exam_id}/check").status_code == 200)
        r = upload(stu, f"/exams/{exam_id}/check", f"/exams/{exam_id}/check")
        t.check("video sent -> pending", r.status_code == 200 and r.get_json()["status"] == "pending")
        t.check("exam page: waiting for the lecturer", "WAITING FOR YOUR LECTURER" in stu.get(f"/exams/{exam_id}").get_data(as_text=True))
        sc = check_row(student_id=stu_user.id)
        t.check("the waiting room shows the student", "Sue Student" in lec.get(f"/studio/exams/{exam_id}/checks").get_data(as_text=True))
        lec.post(f"/studio/exams/{exam_id}/checks/{sc['id']}", data={"csrf_token": tok, "action": "approve"})
        r = stu.post(f"/exams/{exam_id}/start", data={"csrf_token": token(stu, f"/exams/{exam_id}")})
        t.check("let in -> the exam starts", r.status_code == 302 and "/exams/attempts/" in r.headers["Location"])
        t.check("another student's check status is not reachable without the code",
                login(account("Nia Nocode")).get(f"/exams/{exam_id}/check/status").status_code == 404)

        t.section("entry check off")
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "join", "join_enabled": "on", "join_mode": "anyone",
                                                   "guest_results": "graded"})
        t.check("switched off", db.fetch_all("select entry_check from exams where id = :x", {"x": exam_id})[0]["entry_check"] is False)
        h = app.test_client()
        hmail = f"hal-{run}@{DOMAIN}"
        h.post("/join", data={"csrf_token": token(h, "/join"), "code": code, "name": "Hal Guest", "email": hmail})
        h.get(LINK_RE.search(mailer.to(hmail)[-1].text).group(1))
        t.check("guests go straight to the exam page", h.get("/join/exam").status_code == 200)
        t.check("the check page sends them back", h.get("/join/check").headers.get("Location", "").endswith("/join/exam"))
    finally:
        d = {"d": f"%@{DOMAIN}"}
        db.execute(sa.text("delete from exams where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from courses where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from questions where author_id in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from users where email like :d"), d)
    return t.summary()


if __name__ == "__main__":
    sys.exit(main())
