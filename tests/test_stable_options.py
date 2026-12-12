"""Editing a question while its exam is being sat (#76): the options keep their
ids, so a student who picked the right answer keeps it, after a typo fix, a
reorder, an added option and a removed one. The editor warns that the question
is being sat, and a re-mark gives the same marks.

    uv run python -m tests.test_stable_options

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
    users = UserService(db)
    qs = QuestionService(db)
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

    def ids(q):
        return {o.label: o.id for o in qs.get(q.id).options}

    try:
        t.section("the service keeps option ids")
        lec_user = account("Lena Lecturer", True)
        q = qs.create(QuestionCreate(type="mcq", body_md=f"Pick B {run}", points=1, options=[
            {"label": "Alpha", "is_correct": False}, {"label": "Bravo", "is_correct": True}, {"label": "Charlie", "is_correct": False}]),
            author_id=lec_user.id)
        before = ids(q)
        opt = lambda label, ok=False: QuestionOptionCreate(label=label, is_correct=ok)
        qs.replace_answers(q.id, [opt("Alpha"), opt("Bravo!", True), opt("Charlie")], [])
        after = ids(q)
        t.check("a typo fix keeps the id", after["Bravo!"] == before["Bravo"] and after["Alpha"] == before["Alpha"], (before, after))
        qs.replace_answers(q.id, [opt("Charlie"), opt("Bravo!", True), opt("Alpha")], [])
        t.check("a reorder keeps every id", ids(q) == after, ids(q))
        qs.replace_answers(q.id, [opt("Alpha"), opt("Bravo!", True), opt("Charlie"), opt("Delta")], [])
        t.check("an added option is new, the others keep theirs",
                {k: v for k, v in ids(q).items() if k != "Delta"} == after and ids(q)["Delta"] not in after.values())
        qs.replace_answers(q.id, [opt("Alpha"), opt("Bravo!", True), opt("Delta")], [])
        t.check("a removed option is gone, the others keep theirs",
                "Charlie" not in ids(q) and ids(q)["Bravo!"] == before["Bravo"])
        bad = None
        try:
            qs.replace_answers(q.id, [opt("Alpha"), opt("Bravo!")], [])
        except Exception as exc:   # noqa: BLE001
            bad = exc
        t.check("still refused when no option is right, nothing changed", bad is not None and ids(q)["Bravo!"] == before["Bravo"]
                and any(o.is_correct for o in qs.get(q.id).options))

        t.section("an exam being sat while the question is edited")
        lec, stu_user = login(lec_user), account("Sam Student")
        stu = login(stu_user)
        right = ids(q)["Bravo!"]
        tok = token(lec, "/studio/")
        now = datetime.now(UTC)
        r = lec.post("/studio/exams/new", data={"csrf_token": tok, "kind": "scheduled", "title": f"Live edit {run}",
                                                "opens_at": to_local(now - timedelta(hours=1)), "closes_at": to_local(now + timedelta(hours=2)),
                                                "duration_minutes": "30", "question_ids": [str(q.id)]})
        exam_id = int(re.search(r"/studio/exams/(\d+)", r.headers["Location"]).group(1))
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "publish"})
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "join", "join_enabled": "on", "join_mode": "anyone", "guest_results": "graded"})
        code = one("select join_code from exams where id = :x", x=exam_id)["join_code"]
        stu.post("/join", data={"csrf_token": token(stu, "/join"), "code": code})
        r = stu.post(f"/exams/{exam_id}/start", data={"csrf_token": token(stu, f"/exams/{exam_id}")})
        aid = int(re.search(r"/exams/attempts/(\d+)", r.headers["Location"]).group(1))
        stok = token(stu, f"/exams/attempts/{aid}")
        stu.post(f"/exams/attempts/{aid}/save", data={"csrf_token": stok, f"q{q.id}": str(right)})

        page = lec.get(f"/studio/questions/{q.id}").get_data(as_text=True)
        t.check("the editor warns the question is being sat", "Being sat now:" in page and f"Live edit {run}" in page)
        r = lec.post(f"/studio/questions/{q.id}", data={
            "csrf_token": token(lec, f"/studio/questions/{q.id}"), "type": "mcq", "body_md": f"Pick B (fixed) {run}", "points": "1",
            "opt_label": ["Alpha", "Bravo (typo fixed)", "Delta"], "opt_correct": ["1"]})
        t.check("saved, with the warning", r.status_code == 302, r.status_code)
        flash_page = lec.get(r.headers["Location"]).get_data(as_text=True)
        t.check("the saved message says it is being sat", "being sat now" in flash_page and "re-mark" in flash_page)
        t.check("the right option kept its id through the editor", ids(q).get("Bravo (typo fixed)") == right, ids(q))

        page = stu.get(f"/exams/attempts/{aid}").get_data(as_text=True)
        t.check("the student's saved choice is still ticked", re.search(rf'value="{right}"[^>]*checked', page) is not None)
        stu.post(f"/exams/attempts/{aid}", data={"csrf_token": stok, f"q{q.id}": str(right)})
        row = one("select status, score_pct from exam_attempts where id = :a", a=aid)
        t.check("submitted: the right answer gets full marks", float(row["score_pct"]) == 100.0, row)
        r = lec.post(f"/studio/exams/{exam_id}/remark", data={"csrf_token": tok})
        t.check("a re-mark keeps the mark", float(one("select score_pct from exam_attempts where id = :a", a=aid)["score_pct"]) == 100.0)
        page = lec.get(f"/studio/questions/{q.id}").get_data(as_text=True)
        t.check("no attempt in progress, exam still open: still warned", "Being sat now:" in page)
    finally:
        d = {"d": f"%@{DOMAIN}"}
        db.execute(sa.text("delete from exams where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from questions where author_id in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from users where email like :d"), d)
    return t.summary()


if __name__ == "__main__":
    raise SystemExit(main())
