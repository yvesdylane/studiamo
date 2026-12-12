"""The exam deadline (#82): network time is not answering time. Answers saved
after the deadline are refused (5 s slack); the final submission is graded as
sent up to 30 s after it, and marked late; later than that, the attempt is
graded on the answers saved in time.

    uv run python -m tests.test_exam_deadline

Runs against the database in DATABASE_URL; accounts use @studiamo-test.example
and are deleted at the end.
"""

from __future__ import annotations

import os
import re
import tempfile
import uuid
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa

from tests.harness import Checks
from tests.test_web_auth import DOMAIN, FakeMailer, token


def main() -> int:
    os.environ["MARKDOWN_DIR"] = tempfile.mkdtemp(prefix="studiamo-md-")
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

    def one(sql, **params):
        return db.fetch_all(sql, params)[0]

    try:
        lec_user = account("Lena Lecturer", True)
        lec = login(lec_user)
        q = qs.create(QuestionCreate(type="mcq", body_md=f"Pick right {run}", points=1, options=[
            {"label": "Right", "is_correct": True}, {"label": "Wrong", "is_correct": False}]), author_id=lec_user.id)
        right = next(o.id for o in q.options if o.is_correct)
        wrong = next(o.id for o in q.options if not o.is_correct)
        tok = token(lec, "/studio/")
        now = datetime.now(UTC)
        r = lec.post("/studio/exams/new", data={"csrf_token": tok, "kind": "scheduled", "title": f"Deadline {run}",
                                                "opens_at": to_local(now - timedelta(hours=2)), "closes_at": to_local(now + timedelta(hours=2)),
                                                "duration_minutes": "30", "question_ids": [str(q.id)]})
        exam_id = int(re.search(r"/studio/exams/(\d+)", r.headers["Location"]).group(1))
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "publish"})
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "join", "join_enabled": "on", "join_mode": "anyone", "guest_results": "graded"})
        code = one("select join_code from exams where id = :x", x=exam_id)["join_code"]

        def sitting(name, draft_option):
            """A student who saved draft_option, and whose time ran out `over` seconds ago (set later)."""
            c = login(account(name))
            c.post("/join", data={"csrf_token": token(c, "/join"), "code": code})
            r = c.post(f"/exams/{exam_id}/start", data={"csrf_token": token(c, f"/exams/{exam_id}")})
            aid = int(re.search(r"/exams/attempts/(\d+)", r.headers["Location"]).group(1))
            tk = token(c, f"/exams/attempts/{aid}")
            c.post(f"/exams/attempts/{aid}/save", data={"csrf_token": tk, f"q{q.id}": str(draft_option)})
            return c, aid, tk

        def run_out(aid, seconds_over):
            db.execute(sa.text("update exam_attempts set started_at = now() - interval '30 minutes' - make_interval(secs => :s) where id = :a"),
                       {"s": seconds_over, "a": aid})

        def row(aid):
            return one("select score_pct, integrity_events from exam_attempts where id = :a", a=aid)

        late_events = lambda aid: [e for e in (row(aid)["integrity_events"] or []) if e.get("type") == "late_submit"]

        t.section("answers saved after the time")
        c, aid, tk = sitting("Dora Draft", wrong)
        run_out(aid, 8)
        r = c.post(f"/exams/attempts/{aid}/save", data={"csrf_token": tk, f"q{q.id}": str(right)})
        t.check("8 s after the deadline: refused", r.get_json().get("saved") is False, r.get_json())
        t.check("…the answer saved in time stays", one("select draft_answers from exam_attempts where id = :a", a=aid)["draft_answers"][0]["selected_option_ids"] == [wrong])
        c2, aid2, tk2 = sitting("Dan Draft", wrong)
        run_out(aid2, 2)
        t.check("2 s after (clock and network delay): still saved",
                c2.post(f"/exams/attempts/{aid2}/save", data={"csrf_token": tk2, f"q{q.id}": str(right)}).get_json().get("saved") is True)

        t.section("the final submission")
        c, aid, tk = sitting("Sara Slow", wrong)
        run_out(aid, 10)
        c.post(f"/exams/attempts/{aid}", data={"csrf_token": tk, f"q{q.id}": str(right)})
        t.check("10 s late: graded as sent (right)", float(row(aid)["score_pct"]) == 100.0, row(aid))
        t.check("…and marked late, with the seconds", len(late_events(aid)) == 1 and 9 <= late_events(aid)[0]["seconds"] <= 15, late_events(aid))
        page = lec.get(f"/studio/exams/{exam_id}/results").get_data(as_text=True)
        t.check("the lecturer sees it in the results", "s after the time" in page)

        c, aid, tk = sitting("Leo Late", wrong)
        run_out(aid, 60)
        c.post(f"/exams/attempts/{aid}", data={"csrf_token": tk, f"q{q.id}": str(right)})
        t.check("60 s late: graded on the answers saved in time (wrong)", float(row(aid)["score_pct"]) == 0.0, row(aid))

        c, aid, tk = sitting("Tina Ontime", wrong)
        c.post(f"/exams/attempts/{aid}", data={"csrf_token": tk, f"q{q.id}": str(right)})
        t.check("on time: graded as sent, not marked", float(row(aid)["score_pct"]) == 100.0 and not late_events(aid))
    finally:
        d = {"d": f"%@{DOMAIN}"}
        db.execute(sa.text("delete from exams where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from questions where author_id in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from users where email like :d"), d)
    return t.summary()


if __name__ == "__main__":
    raise SystemExit(main())
