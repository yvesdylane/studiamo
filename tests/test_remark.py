"""Re-marking an exam after a correction (#21): every submitted attempt is
marked again with the current answer keys and points; marks given by hand are
kept; best marks and exp follow, up or down. Older attempts (answers not
stored) are read back from their record.

    uv run python -m tests.test_remark

Runs against the real database in .env; accounts use @studiamo-test.example and
are deleted at the end.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import sqlalchemy as sa

from tests.harness import Checks
from tests.test_web_auth import DOMAIN, FakeMailer, token


def main() -> int:
    os.environ["MARKDOWN_DIR"] = tempfile.mkdtemp(prefix="studiamo-md-")
    from src.app import create_app
    from src.progress.service.ProgressService import ProgressService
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
    users = UserService(db)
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
        lec_user, a_user, b_user = account("Remy Lecturer", True), account("Ada Answer"), account("Ben Answer")
        lec, a, b = login(lec_user), login(a_user), login(b_user)
        qs = QuestionService(db)
        mcq = qs.create(QuestionCreate(type="mcq", body_md=f"3 + 3 = ? {run}", points=1, options=[
            {"label": "6", "is_correct": False}, {"label": "7", "is_correct": True}]), author_id=lec_user.id)   # wrong key, on purpose
        essay = qs.create(QuestionCreate(type="essay", body_md=f"Explain addition. {run}", points=5), author_id=lec_user.id)
        six = next(o.id for o in mcq.options if o.label == "6")
        seven = next(o.id for o in mcq.options if o.label == "7")
        tok = token(lec, "/studio/")
        now = datetime.now(UTC)
        r = lec.post("/studio/exams/new", data={"csrf_token": tok, "kind": "scheduled", "title": f"Remark {run}",
                                                "opens_at": to_local(now - timedelta(hours=1)), "closes_at": to_local(now + timedelta(hours=2)),
                                                "duration_minutes": "30", "question_ids": [str(mcq.id), str(essay.id)], "shuffle_questions": "on"})
        exam_id = int(re.search(r"/studio/exams/(\d+)", r.headers["Location"]).group(1))
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "publish"})
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "join", "join_enabled": "on", "join_mode": "anyone", "guest_results": "graded"})
        code = one("select join_code from exams where id = :x", x=exam_id)["join_code"]
        ProgressService(db).set_exam_exp(exam_id, 100)

        def sit(c, option):
            c.post("/join", data={"csrf_token": token(c, "/join"), "code": code})
            r = c.post(f"/exams/{exam_id}/start", data={"csrf_token": token(c, f"/exams/{exam_id}")})
            aid = int(re.search(r"/exams/attempts/(\d+)", r.headers["Location"]).group(1))
            c.post(f"/exams/attempts/{aid}", data={"csrf_token": token(c, f"/exams/attempts/{aid}"), f"q{mcq.id}": str(option),
                                                   f"q{essay.id}": "Addition puts numbers together.\n> not a quote | with a bar"})
            return aid

        def hand_grade(aid, points):
            r = lec.post(f"/studio/grade/exam/{aid}", data={"csrf_token": token(lec, f"/studio/grade/exam/{aid}"), f"points_{essay.id}": str(points)})
            return r.status_code

        ta, tb = sit(a, six), sit(b, seven)
        hand_grade(ta, 4)
        hand_grade(tb, 1)
        row = lambda aid: one("select status, score_pct, points_earned, answers, manual_points from exam_attempts where id = :a", a=aid)
        t.section("before the correction")
        t.check("answers and hand marks are stored", row(tb)["answers"] and row(tb)["manual_points"] == {str(essay.id): "1.00"}, row(tb))
        t.check("A (right answer, wrong key): 4/6", float(row(ta)["score_pct"]) == 66.67)
        t.check("B (wrong answer, wrong key): 2/6", float(row(tb)["score_pct"]) == 33.33)
        mark = lambda u: one("select best_score_pct, exp_earned from student_mark_for_exams where exam_id = :x and student_id = :s", x=exam_id, s=u.id)
        total = lambda u: one("select total_exp from player_stats where user_id = :u", u=u.id)["total_exp"]
        b_before = total(b_user)
        t.check("B earned 33 exp", mark(b_user)["exp_earned"] == 33)
        # A is an older attempt: nothing stored, only its record
        db.execute(sa.text("update exam_attempts set answers = null, manual_points = '{}' where id = :a"), {"a": ta})

        t.section("correct the key and re-mark")
        db.execute(sa.text("update question_options set is_correct = (id = :six) where question_id = :q"), {"six": six, "q": mcq.id})
        page = lec.get(f"/studio/exams/{exam_id}/results").get_data(as_text=True)
        t.check("results page has RE-MARK ALL", "RE-MARK ALL" in page and f"/studio/exams/{exam_id}/remark" in page)
        other = login(account("Olga Other", True))
        t.check("another lecturer cannot re-mark (404)", other.post(f"/studio/exams/{exam_id}/remark", data={"csrf_token": token(other, "/studio/")}).status_code == 404)
        r = lec.post(f"/studio/exams/{exam_id}/remark", data={"csrf_token": tok})
        page = lec.get(r.headers["Location"]).get_data(as_text=True)
        t.check("done: 2 attempts, both changed", "Re-marked 2 attempt(s): 2 changed" in page and "Re-marked " in page)
        t.check("A (old record read back): now 5/6, hand mark kept", float(row(ta)["score_pct"]) == 83.33 and row(ta)["status"] == "graded"
                and row(ta)["manual_points"] == {str(essay.id): "4.00"}, row(ta))
        t.check("A's answers are now stored", row(ta)["answers"] and any(x.get("selected_option_ids") == [six] for x in row(ta)["answers"]))
        t.check("B: now 1/6, hand mark kept", float(row(tb)["score_pct"]) == 16.67)
        t.check("A's best mark and exp go up (83)", float(mark(a_user)["best_score_pct"]) == 83.33 and mark(a_user)["exp_earned"] == 83)
        t.check("B's best mark and exp go down (16)", float(mark(b_user)["best_score_pct"]) == 16.67 and mark(b_user)["exp_earned"] == 16)
        t.check("B's total exp lost the difference (17)", total(b_user) == b_before - 17, (b_before, total(b_user)))
        ledger = one("select amount from exp_ledger where student_id = :s and source = 'exam' and source_id = :x order by id desc limit 1", s=b_user.id, x=exam_id)
        t.check("B's exp history shows the correction", ledger["amount"] == -17)
        t.check("the written answer survived the round trip (quote and bar)",
                any("> not a quote | with a bar" in (x.get("answer_text") or "") for x in row(ta)["answers"]), row(ta)["answers"])
        t.check("re-marking again changes nothing", "2 attempt(s): 0 changed" in lec.get(lec.post(
            f"/studio/exams/{exam_id}/remark", data={"csrf_token": tok}).headers["Location"]).get_data(as_text=True))
        lobby = b.get("/dashboard").get_data(as_text=True)
        t.check("the student's exp history shows −17 (correction)", "−17" in lobby and "(correction)" in lobby)
    finally:
        d = {"d": f"%@{DOMAIN}"}
        db.execute(sa.text("delete from exams where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from questions where author_id in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from users where email like :d"), d)
    return t.summary()


if __name__ == "__main__":
    sys.exit(main())
