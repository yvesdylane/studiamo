"""Several attempts on a timed exam (issue #12) and a player's profile from the
leaderboard: skill graph, stats and badges (issue #13).

    uv run python -m tests.test_attempts_and_profiles

Runs against the real database in .env; accounts use @studiamo-test.example and
are deleted at the end.
"""

from __future__ import annotations

import io
import os
import re
import sys
import tempfile
import uuid
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa

from tests.harness import Checks
from tests.test_exam_guard import LINK_RE
from tests.test_web_auth import DOMAIN, FakeMailer, token


def main() -> int:
    os.environ["MARKDOWN_DIR"] = tempfile.mkdtemp(prefix="studiamo-md-")
    from openpyxl import load_workbook

    from src.app import create_app
    from src.user.dto.UserDto import UserCreate, UserRolesUpdate
    from src.user.models.User import UserRole
    from src.user.service.UserService import UserService
    from src.web.studio_tests import to_local

    app = create_app()
    app.config["RATE_LIMITS"] = 0
    mailer = FakeMailer()
    app.extensions["mailer"] = mailer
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

    def text(c, path):
        return c.get(path).get_data(as_text=True)

    try:
        lec_user, stu_user = account("Lena Lecturer", True), account("Sami Student")
        lec, stu = login(lec_user), login(stu_user)
        tok = token(lec, "/studio/")
        body = f"3 + 3 = ? {run}"
        lec.post("/studio/questions/new", data={"csrf_token": tok, "type": "mcq", "body_md": body, "points": "1",
                                                "opt_label": ["6", "7"], "opt_correct": ["0"]})
        qid = db.fetch_all("select id from questions where body_md = :b", {"b": body})[0]["id"]
        opts = db.fetch_all("select id, is_correct from question_options where question_id = :q", {"q": qid})
        right = next(o["id"] for o in opts if o["is_correct"])
        wrong = next(o["id"] for o in opts if not o["is_correct"])
        now = datetime.now(UTC)
        form = {"csrf_token": tok, "kind": "scheduled", "title": f"Twice {run}", "opens_at": to_local(now - timedelta(hours=1)),
                "closes_at": to_local(now + timedelta(hours=2)), "duration_minutes": "30", "question_ids": [str(qid)]}

        # ---------------------------------------------------------------- #12
        t.section("setting the number of attempts")
        page = text(lec, "/studio/exams/new")
        t.check("the new-exam form asks for ATTEMPTS (1 by default)", 'name="max_attempts"' in page and 'max="10"' in page)
        r = lec.post("/studio/exams/new", data={**form, "max_attempts": "11"})
        t.check("more than 10 is refused", r.status_code == 400 and "1 to 10 attempts" in r.get_data(as_text=True))
        r = lec.post("/studio/exams/new", data={**form, "max_attempts": "2"})
        exam_id = int(re.search(r"/studio/exams/(\d+)", r.headers["Location"]).group(1))
        t.check("2 attempts saved", db.fetch_all("select max_attempts from exams where id = :x", {"x": exam_id})[0]["max_attempts"] == 2)
        t.check("the edit page shows it", 'name="max_attempts" value="2"' in text(lec, f"/studio/exams/{exam_id}"))
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "publish"})
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "join", "join_enabled": "on",
                                                   "join_mode": "anyone", "guest_results": "manual"})
        code = db.fetch_all("select join_code from exams where id = :x", {"x": exam_id})[0]["join_code"]

        t.section("a student takes it twice; the best counts")
        stu.post("/join", data={"csrf_token": token(stu, "/join"), "code": code})
        t.check("the exam page says 2 attempts", "2 attempts" in text(stu, f"/exams/{exam_id}"))

        def take(c, answer):
            r = c.post(f"/exams/{exam_id}/start", data={"csrf_token": token(c, f"/exams/{exam_id}")})
            m = re.search(r"/exams/attempts/(\d+)", r.headers.get("Location", ""))
            if not m:
                return None
            aid = int(m.group(1))
            c.post(f"/exams/attempts/{aid}", data={"csrf_token": token(c, f"/exams/attempts/{aid}"), f"q{qid}": str(answer)})
            return aid

        first = take(stu, right)
        t.check("after the 1st attempt: 1 left, START again", first and "1 attempt left" in text(stu, f"/exams/{exam_id}")
                and "START EXAM" in text(stu, f"/exams/{exam_id}"))
        second = take(stu, wrong)
        rows = {r["id"]: r for r in db.fetch_all("select id, attempt_no, score_pct from exam_attempts where exam_id = :x", {"x": exam_id})}
        t.check("a 2nd full attempt, numbered 2", second and rows[second]["attempt_no"] == 2 and float(rows[second]["score_pct"]) == 0)
        t.check("a 3rd is refused", take(stu, right) is None and "used every attempt" in text(stu, f"/exams/{exam_id}"))
        mark = db.fetch_all("select best_score_pct from student_mark_for_exams where exam_id = :x and student_id = :s",
                            {"x": exam_id, "s": stu_user.id})[0]
        t.check("the mark kept is the best (100%, not the last 0%)", float(mark["best_score_pct"]) == 100.0)
        page = text(lec, f"/studio/exams/{exam_id}/results")
        t.check("results: both attempts, the 1st marked BEST", page.count("<td class=\"text-center\">1 <span class=\"tag ok\"") == 1
                and "BEST" in page and page.count(">BEST<") == 1)
        sheet = load_workbook(io.BytesIO(lec.get(f"/studio/exams/{exam_id}/results.xlsx").data)).active
        head = [c.value for c in sheet[1]]
        counted = [row for row in sheet.iter_rows(min_row=2, values_only=True) if row[head.index("Counts (best)")] == "✓"]
        t.check("the Excel export says which attempt counts", len(counted) == 1 and counted[0][head.index("Attempt")] == 1)

        t.section("guests get the same attempts; the best result is emailed")
        g = app.test_client()
        gmail = f"gina-{run}@{DOMAIN}"
        g.post("/join", data={"csrf_token": token(g, "/join"), "code": code, "name": "Gina Guest", "email": gmail})
        g.get(LINK_RE.search(mailer.to(gmail)[-1].text).group(1))

        def guest_take(answer):
            page = g.get("/join/exam").get_data(as_text=True)
            if "START EXAM" not in page:     # every attempt used: no Start button
                return None
            r = g.post("/join/start", data={"csrf_token": token(g, "/join/exam")})
            m = re.search(r"/join/attempt/(\d+)", r.headers.get("Location", ""))
            if not m:
                return None
            aid = int(m.group(1))
            g.post(f"/join/attempt/{aid}", data={"csrf_token": token(g, f"/join/attempt/{aid}"), f"q{qid}": str(answer)})
            return aid

        ga1, ga2, ga3 = guest_take(wrong), guest_take(right), guest_take(right)
        t.check("two guest attempts, then no Start button", ga1 and ga2 and ga3 is None
                and "already taken" in g.get("/join/exam").get_data(as_text=True))
        lec.post(f"/studio/exams/{exam_id}/email-results", data={"csrf_token": tok})
        sent = [m for m in mailer.to(gmail) if "result" in m.subject.lower()]
        t.check("the guest is emailed their best result (100%)", len(sent) == 1 and "100%" in sent[0].text, [m.text[:80] for m in sent])

        t.section("raising the number later")
        f2 = {k: v for k, v in form.items() if k != "kind"}
        lec.post(f"/studio/exams/{exam_id}", data={**f2, "action": "save", "max_attempts": "3", "title": f"Twice {run}"})
        t.check("3 attempts now: the student may start again", take(stu, right) is not None)

        # ---------------------------------------------------------------- #13
        t.section("a player's profile from the leaderboard")
        viewer = login(account("Vera Viewer"))
        before = db.fetch_all("select count(*) n from student_daily_tasks where student_id = :s", {"s": stu_user.id})[0]["n"]
        page = text(viewer, f"/users/{stu_user.id}")
        t.check("skill graph", "SKILL GRAPH" in page and "<svg" in page and "Skill graph of Sami Student" in page)
        t.check("stats: streak, study time, exams with their average", "Streak" in page and "Study time" in page and "Exams taken" in page
                and "average" in page)
        t.check("badges, earned and not yet", 'id="achievements"' in page and "First steps" in page and "Not earned yet" in page)
        after = db.fetch_all("select count(*) n from student_daily_tasks where student_id = :s", {"s": stu_user.id})[0]["n"]
        t.check("looking at a profile does not give that player daily tasks", after == before)
        board = text(viewer, "/leaderboard")
        t.check("the leaderboard links to the profile", f"/users/{stu_user.id}" in board)
        db.execute(sa.text("update users set ranking_visibility = 'anonymous' where id = :u"), {"u": stu_user.id})
        page = text(viewer, f"/users/{stu_user.id}")
        t.check("a player who is anonymous keeps it private", "keeps their progress private" in page and "SKILL GRAPH" not in page)
        t.check("…but sees their own", "SKILL GRAPH" in text(stu, f"/users/{stu_user.id}"))
    finally:
        d = {"d": f"%@{DOMAIN}"}
        db.execute(sa.text("delete from exams where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from questions where author_id in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from users where email like :d"), d)
    return t.summary()


if __name__ == "__main__":
    sys.exit(main())
