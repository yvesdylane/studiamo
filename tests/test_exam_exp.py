"""Only admins set an exam's exp; students who took it earlier get it then,
and later changes adjust it both ways.

    uv run python -m tests.test_exam_exp

Runs against the database in .env; accounts use @studiamo-test.example and are
deleted at the end. Do not run it at the same time as another web test.
"""

from __future__ import annotations

import os
import sys
import tempfile
import uuid
from decimal import Decimal

import sqlalchemy as sa

from tests.harness import Checks
from tests.test_web_auth import DOMAIN


def main() -> int:
    os.environ["MARKDOWN_DIR"] = tempfile.mkdtemp(prefix="studiamo-md-")
    from flask import url_for

    from src.app import create_app
    from src.exam.models.Exam import Exam
    from src.progress.service.ProgressService import ProgressService, record_exam_result
    from src.user.dto.UserDto import UserCreate, UserRolesUpdate
    from src.user.models.User import UserRole
    from src.user.service.ApiTokenService import ApiTokenService
    from src.user.service.UserService import UserService
    from src.web.security import SESSION_ADMIN_KEY, SESSION_USER_KEY

    app = create_app()
    app.config["CSRF_DISABLED"] = True
    db = app.extensions["db"]
    users = UserService(db)
    progress = ProgressService(db)
    t = Checks()
    run = uuid.uuid4().hex[:6]

    def account(name, lecturer=False):
        u = users.create(UserCreate(name=name, email=f"{name.lower().replace(' ', '')}-{run}@{DOMAIN}", password="correct-horse-9", accepted_terms=True))
        users.mark_email_verified(u.id, u.email)
        if lecturer:
            users.set_roles(u.id, UserRolesUpdate(roles=[UserRole.STUDENT, UserRole.LECTURER]))
        return users.get(u.id)

    def client_for(user, admin=False):
        c = app.test_client()
        with c.session_transaction() as s:
            s[SESSION_USER_KEY] = user.id
            if admin:
                s[SESSION_ADMIN_KEY] = user.email
        return c

    def one(sql, **params):
        with db.engine.connect() as conn:
            return conn.execute(sa.text(sql), params).first()

    def stats(user_id):
        """exp and Xexp the student got from this exam (daily tasks and badges aside)"""
        row = one("select coalesce(sum(amount), 0), coalesce(sum(xexp), 0) from exp_ledger"
                  " where student_id = :u and source = 'exam' and source_id = :x", u=user_id, x=exam_id)
        return (int(row[0]), Decimal(row[1]))

    def take(student, exam_id, pct):
        with db.session() as session:
            record_exam_result(session, student.id, session.get(Exam, exam_id), Decimal(pct))

    try:
        lec, admin = account("Lea Lecturer", True), account("Ada Admin")
        s1, s2 = account("Sam Student"), account("Tia Student")
        app.config["ADMIN_EMAILS"] = frozenset({admin.email})
        key, _unused = ApiTokenService(db).create(lec.id, "test")

        t.section("a lecturer's exam starts without exp")
        r = app.test_client().post("/mcp", headers={"Authorization": f"Bearer {key}"}, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "create_exam", "arguments": {
                "title": f"Exp test {run}", "opens_in_minutes": 0, "join": "anyone",
                "questions": [{"question": f"Q {run}", "options": ["A", "B"], "correct": [1]}]}}})
        import json
        info = json.loads(r.get_json()["result"]["content"][0]["text"])
        exam_id = info["exam_id"]
        exam = one("select max_exp, exp_set_at from exams where id = :x", x=exam_id)
        t.check("max_exp 0 and not set", tuple(exam) == (0, None), exam)
        t.check("MCP says an admin sets it", "admin" in str(info.get("exp")), info.get("exp"))

        with app.test_request_context():
            edit_url = url_for("studio_tests.edit_exam", exam_id=exam_id)
            exam_url = url_for("tests.exam", exam_id=exam_id)
        page = client_for(lec).get(edit_url).get_data(as_text=True)
        t.check("lecturer's editor has no exp field", 'name="max_exp"' not in page)
        t.check("lecturer's editor says an admin sets it", "An admin sets the exp and Xexp" in page)

        t.section("taking it before the exp is set gives nothing")
        take(s1, exam_id, 80)
        take(s2, exam_id, 50)
        t.check("student 1 has no exp from it yet", stats(s1.id) == (0, Decimal(0)), stats(s1.id))
        page = client_for(s1).get(exam_url)
        t.check("student sees it waits for an admin", "waiting for an admin" in page.get_data(as_text=True) or page.status_code != 200,
                page.status_code)

        t.section("the admin sees it and sets the exp")
        adm = client_for(admin, admin=True)
        listed = any(f"Exp test {run}" in adm.get(f"/admin/exam-exp?page={n}").get_data(as_text=True) for n in range(1, 40))
        t.check("listed under exams waiting for exp (oldest first, in pages)", listed)
        r = client_for(admin, admin=True).post(f"/admin/exams/{exam_id}/exp", data={"max_exp": "100"})
        t.check("set: redirect back", r.status_code == 302, r.status_code)
        t.check("student 1 (80%) got 80 exp and 68 Xexp", stats(s1.id) == (80, Decimal("68.00")), stats(s1.id))
        t.check("student 2 (50%) got 50 exp, no Xexp", stats(s2.id) == (50, Decimal("0.00")), stats(s2.id))
        page = client_for(admin, admin=True).get("/admin/").get_data(as_text=True)
        t.check("no longer listed", f"Exp test {run}" not in page)

        t.section("later changes")
        progress.set_exam_exp(exam_id, 150)
        t.check("raised to 150: student 1 gets the difference (+40, +34)", stats(s1.id) == (120, Decimal("102.00")), stats(s1.id))
        progress.set_exam_exp(exam_id, 50)
        t.check("lowered to 50: the difference is taken back (80% of 50 = 40 exp, 34 Xexp)", stats(s1.id) == (40, Decimal("34.00")), stats(s1.id))
        progress.set_exam_exp(exam_id, 150)
        t.check("raised to 150 again: back to 120", stats(s1.id) == (120, Decimal("102.00")), stats(s1.id))
        take(s2, exam_id, 90)
        t.check("a retry after it is set pays at once (90% of 150 = 135)", stats(s2.id)[0] == 135, stats(s2.id))

        t.section("lecturers cannot set it")
        r = client_for(lec).post(f"/admin/exams/{exam_id}/exp", data={"max_exp": "999"})
        t.check("admin route refused", r.status_code in (302, 403, 404), r.status_code)
        client_for(lec).post(edit_url, data={"action": "save", "title": f"Exp test {run}", "max_exp": "999",
                                             "opens_at": "2030-01-01T09:00", "closes_at": "2030-01-01T11:00"})
        mx = one("select max_exp from exams where id = :x", x=exam_id)[0]
        t.check("lecturer's form ignores max_exp", mx == 150, mx)
    finally:
        d = {"d": f"%-{run}@{DOMAIN}"}
        db.execute(sa.text("delete from exams where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from questions where author_id in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from users where email like :d"), d)
    return t.summary()


if __name__ == "__main__":
    sys.exit(main())
