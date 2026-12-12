"""Every attempt is graded against the exam the student received (#80): the
questions are frozen when an attempt starts. Edits reach only attempts
started later, until a re-mark applies them on purpose. Attempts started
before snapshots keep reading the live question.

    uv run python -m tests.test_attempt_snapshots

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
    from src.question.dto.QuestionDto import QuestionCreate, QuestionUpdate
    from src.question.dto.QuestionOptionDto import QuestionOptionCreate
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
        q = qs.create(QuestionCreate(type="mcq", body_md=f"Old wording {run}", points=2, options=[
            {"label": "Answer A", "is_correct": True}, {"label": "Answer B", "is_correct": False}]), author_id=lec_user.id)
        a_id = next(o.id for o in q.options if o.label == "Answer A")
        b_id = next(o.id for o in q.options if o.label == "Answer B")
        tok = token(lec, "/studio/")
        now = datetime.now(UTC)
        r = lec.post("/studio/exams/new", data={"csrf_token": tok, "kind": "scheduled", "title": f"Snapshots {run}",
                                                "opens_at": to_local(now - timedelta(hours=1)), "closes_at": to_local(now + timedelta(hours=2)),
                                                "duration_minutes": "30", "question_ids": [str(q.id)]})
        exam_id = int(re.search(r"/studio/exams/(\d+)", r.headers["Location"]).group(1))
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "publish"})
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "join", "join_enabled": "on", "join_mode": "anyone", "guest_results": "graded"})
        code = one("select join_code from exams where id = :x", x=exam_id)["join_code"]

        def start(c):
            c.post("/join", data={"csrf_token": token(c, "/join"), "code": code})
            r = c.post(f"/exams/{exam_id}/start", data={"csrf_token": token(c, f"/exams/{exam_id}")})
            return int(re.search(r"/exams/attempts/(\d+)", r.headers["Location"]).group(1))

        def submit(c, aid, option):
            c.post(f"/exams/attempts/{aid}", data={"csrf_token": token(c, f"/exams/attempts/{aid}"), f"q{q.id}": str(option)})
            return one("select points_earned, points_possible, score_pct from exam_attempts where id = :a", a=aid)

        t.section("an attempt started before the edit")
        early_user = account("Early Student")
        early = login(early_user)
        early_id = start(early)
        snap = one("select snapshot from exam_attempt_questions where attempt_id = :a", a=early_id)["snapshot"]
        t.check("its question is frozen when it starts", snap and snap["body_md"] == f"Old wording {run}" and snap["points"] == "2.00"
                and [o["is_correct"] for o in snap["options"]] == [True, False], snap)

        qs.update_with_answers(q.id, QuestionUpdate(body_md=f"New wording {run}", points=5),
                               [QuestionOptionCreate(label="Answer A", is_correct=False), QuestionOptionCreate(label="Answer B", is_correct=True)], [])
        page = early.get(f"/exams/attempts/{early_id}").get_data(as_text=True)
        t.check("it still shows the wording it started with", f"Old wording {run}" in page and f"New wording {run}" not in page)
        row = submit(early, early_id, a_id)
        t.check("it is graded against its own key and points: A right, 2/2", float(row["points_earned"]) == 2 and float(row["points_possible"]) == 2, row)
        result = lec.get(f"/results/exam/{early_id}").get_data(as_text=True)   # students see the review once the exam closes
        t.check("its record (seen by the lecturer) shows the old wording", f"Old wording {run}" in result and f"New wording {run}" not in result)

        t.section("an attempt started after the edit")
        late_user = account("Late Student")
        late = login(late_user)
        late_id = start(late)
        page = late.get(f"/exams/attempts/{late_id}").get_data(as_text=True)
        t.check("it shows the new wording", f"New wording {run}" in page)
        row = submit(late, late_id, b_id)
        t.check("it is graded against the new key and points: B right, 5/5", float(row["points_earned"]) == 5 and float(row["points_possible"]) == 5, row)

        t.section("a re-mark applies the correction on purpose")
        lec.post(f"/studio/exams/{exam_id}/remark", data={"csrf_token": tok})
        early_row = one("select points_earned, points_possible, score_pct from exam_attempts where id = :a", a=early_id)
        t.check("the early attempt now uses the new key: A wrong, 0/5", float(early_row["points_earned"]) == 0 and float(early_row["points_possible"]) == 5, early_row)
        snap = one("select snapshot from exam_attempt_questions where attempt_id = :a", a=early_id)["snapshot"]
        t.check("…and its snapshot was refreshed", snap["body_md"] == f"New wording {run}" and snap["points"] == "5.00")
        late_row = one("select score_pct from exam_attempts where id = :a", a=late_id)
        t.check("the late attempt keeps full marks", float(late_row["score_pct"]) == 100.0)

        t.section("attempts from before snapshots")
        db.execute(sa.text("update exam_attempt_questions set snapshot = null where attempt_id = :a"), {"a": late_id})
        result = lec.get(f"/results/exam/{late_id}")
        t.check("still open, with the live question", result.status_code == 200 and f"New wording {run}" in result.get_data(as_text=True))
        lec.post(f"/studio/exams/{exam_id}/remark", data={"csrf_token": tok})
        t.check("a re-mark still works and gives it a snapshot", float(one("select score_pct from exam_attempts where id = :a", a=late_id)["score_pct"]) == 100.0
                and one("select snapshot from exam_attempt_questions where attempt_id = :a", a=late_id)["snapshot"] is not None)
    finally:
        d = {"d": f"%@{DOMAIN}"}
        db.execute(sa.text("delete from exams where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from questions where author_id in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from users where email like :d"), d)
    return t.summary()


if __name__ == "__main__":
    raise SystemExit(main())
