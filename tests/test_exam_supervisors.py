"""Exam supervisors: a lecturer adds people (by account email) to help watch an
exam. They see the results live, watch/listen, end an attempt and use the
waiting room; they cannot edit, grade, export or email results.

    uv run python -m tests.test_exam_supervisors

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

import sqlalchemy as sa

from tests.harness import Checks
from tests.test_web_auth import DOMAIN, FakeMailer, token


def main() -> int:
    os.environ["MARKDOWN_DIR"] = tempfile.mkdtemp(prefix="studiamo-md-")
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

    try:
        lec_user, helper_user, colleague_user, stranger_user, student_user = (
            account("Lara Lecturer", True), account("Hugo Helper"), account("Cora Colleague", True),
            account("Sid Stranger"), account("Tina Taker"))
        lec, helper, colleague, stranger, student = map(login, (lec_user, helper_user, colleague_user, stranger_user, student_user))
        tok = token(lec, "/studio/")
        body = f"2 + 2 = ? {run}"
        lec.post("/studio/questions/new", data={"csrf_token": tok, "type": "mcq", "body_md": body, "points": "1",
                                                "opt_label": ["4", "5"], "opt_correct": ["0"]})
        qid = db.fetch_all("select id from questions where body_md = :b", {"b": body})[0]["id"]
        now = datetime.now(UTC)
        r = lec.post("/studio/exams/new", data={"csrf_token": tok, "kind": "scheduled", "title": f"Supervised {run}",
                                                "opens_at": to_local(now - timedelta(hours=1)), "closes_at": to_local(now + timedelta(hours=2)),
                                                "duration_minutes": "30", "question_ids": [str(qid)]})
        exam_id = int(re.search(r"/studio/exams/(\d+)", r.headers["Location"]).group(1))
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "publish"})
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "join", "join_enabled": "on",
                                                   "join_mode": "anyone", "guest_results": "graded", "entry_check": "on"})
        results = f"/studio/exams/{exam_id}/results"

        t.section("before: only the lecturer")
        t.check("a student cannot open the results (404)", helper.get(results).status_code == 404)
        page = lec.get(f"/studio/exams/{exam_id}").get_data(as_text=True)
        t.check("the exam page has a Supervisors section", 'id="supervisors"' in page and "ADD SUPERVISOR" in page)

        t.section("adding")
        add = lambda email: lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "add_supervisor", "supervisor_email": email})
        r = add(helper_user.email.upper())
        t.check("added by email (any case)", r.status_code == 302 and r.headers["Location"].endswith("#supervisors"))
        mail = mailer.to(helper_user.email)
        t.check("they get an email with the results link", mail and f"/studio/exams/{exam_id}/results" in mail[-1].text
                and "Lara Lecturer" in mail[-1].text)
        page = lec.get(f"/studio/exams/{exam_id}").get_data(as_text=True)
        t.check("listed on the exam page", helper_user.email in page and "REMOVE" in page)
        r = add(f"nobody-{run}@{DOMAIN}")
        t.check("an email without an account: told to register first", r.status_code == 400
                and "No Studiamo account uses" in r.get_data(as_text=True))
        t.check("adding yourself: refused", "That is you" in add(lec_user.email).get_data(as_text=True))
        sent = len(mailer.to(helper_user.email))
        add(helper_user.email)
        t.check("adding twice: no second email", len(mailer.to(helper_user.email)) == sent)
        t.check("a supervisor cannot add supervisors (404)", helper.post(f"/studio/exams/{exam_id}", data={
            "csrf_token": token(helper, "/courses"), "action": "add_supervisor", "supervisor_email": stranger_user.email}).status_code == 404)
        add(colleague_user.email)

        t.section("what a supervisor sees")
        lobby = helper.get("/dashboard").get_data(as_text=True)
        t.check("the home page has SUPERVISE (1)", "SUPERVISE (1)" in lobby and "/supervise" in lobby)
        page = helper.get("/supervise").get_data(as_text=True)
        t.check("/supervise lists the exam with its lecturer", f"Supervised {run}" in page and "Lara Lecturer" in page and results in page)
        page = helper.get(results).get_data(as_text=True)
        t.check("results page opens, marked as supervising", "YOU SUPERVISE THIS EXAM" in page)
        t.check("no export, grading or editing links", "results.xlsx" not in page and "/studio/grade/" not in page
                and f'href="/studio/exams/{exam_id}"' not in page)
        t.check("but export, edit and grading stay closed (404)", helper.get(f"{results}.xlsx").status_code == 404
                and helper.get(f"/studio/exams/{exam_id}").status_code == 404)
        t.check("the waiting room opens", helper.get(f"/studio/exams/{exam_id}/checks").status_code == 200)
        t.check("a lecturer who supervises sees the results but cannot edit", colleague.get(results).status_code == 200
                and colleague.get(f"/studio/exams/{exam_id}").status_code == 404)
        t.check("someone not added: 404", stranger.get(results).status_code == 404 and stranger.get("/supervise").status_code == 200
                and "No lecturer has added you" in stranger.get("/supervise").get_data(as_text=True))

        t.section("the side panel")
        page = helper.get("/join").get_data(as_text=True)
        t.check("Join an exam shows the panel with the running exam", 'id="supervise-panel"' in page and f"Supervised {run}" in page
                and "JOIN AS SUPERVISOR" in page and results in page and "students writing now" in page)
        t.check("…and the waiting room link (entry check on)", f"/studio/exams/{exam_id}/checks" in page)
        t.check("the Exams page shows it", 'id="supervise-panel"' in helper.get("/exams").get_data(as_text=True))
        t.check("the home page shows it too", 'id="supervise-panel"' in helper.get("/dashboard").get_data(as_text=True))
        t.check("not on unrelated pages", 'id="supervise-panel"' not in helper.get("/account/settings").get_data(as_text=True))
        t.check("nobody else gets a panel", 'id="supervise-panel"' not in stranger.get("/join").get_data(as_text=True))
        later = lec.post("/studio/exams/new", data={"csrf_token": tok, "kind": "scheduled", "title": f"Later {run}",
                                                    "opens_at": to_local(now + timedelta(hours=5)), "closes_at": to_local(now + timedelta(hours=7)),
                                                    "duration_minutes": "30", "question_ids": [str(qid)]})
        later_id = int(re.search(r"/studio/exams/(\d+)", later.headers["Location"]).group(1))
        add_to = lambda eid, email: lec.post(f"/studio/exams/{eid}", data={"csrf_token": tok, "action": "add_supervisor", "supervisor_email": email})
        add_to(later_id, helper_user.email)
        page = helper.get("/join").get_data(as_text=True)
        t.check("an upcoming exam is listed after the running one", page.index(f"Supervised {run}") < page.index(f"Later {run}")
                and "Starts soon" in page and "OPEN »" in page)
        page = helper.get(f"/exams/{exam_id}").get_data(as_text=True)
        t.check("the exam's own page: 'you supervise it', no Start button", "You supervise this exam" in page
                and "START EXAM" not in page and results in page)
        r = helper.post(f"/exams/{exam_id}/start", data={"csrf_token": token(helper, f"/exams/{exam_id}")})
        t.check("a supervisor cannot start the exam", r.status_code == 302 and not db.fetch_all(
            "select 1 from exam_attempts where exam_id = :x and student_id = :u", {"x": exam_id, "u": helper_user.id}))
        code = db.fetch_all("select join_code from exams where id=:x", {"x": exam_id})[0]["join_code"]
        r = helper.post("/join", data={"csrf_token": token(helper, "/join"), "code": code})
        t.check("typing the code leads to the exam page (as supervisor)", r.status_code == 302 and r.headers["Location"].endswith(f"/exams/{exam_id}"))

        t.section("supervising live")
        db.execute(sa.text("update exams set entry_check = false where id = :x"), {"x": exam_id})
        student.post("/join", data={"csrf_token": token(student, "/join"), "code": db.fetch_all("select join_code from exams where id=:x", {"x": exam_id})[0]["join_code"]})
        r = student.post(f"/exams/{exam_id}/start", data={"csrf_token": token(student, f"/exams/{exam_id}")})
        attempt = int(re.search(r"/exams/attempts/(\d+)", r.headers["Location"]).group(1))
        htok = token(helper, results)
        page = helper.get(results).get_data(as_text=True)
        t.check("WATCH and END NOW on the open attempt", f'data-attempt="{attempt}"' in page and "END NOW" in page)
        r = helper.post(f"/studio/exams/{exam_id}/attempts/{attempt}/av", data={"csrf_token": htok, "kind": "video"})
        sid = r.get_json().get("id")
        t.check("the supervisor can ask to watch", r.status_code == 200 and helper.get(f"/studio/exams/{exam_id}/av/{sid}").status_code == 200)
        t.check("…and stop", helper.post(f"/studio/exams/{exam_id}/av/{sid}/stop", data={"csrf_token": htok}).status_code == 200)
        t.check("a stranger cannot watch (404)", stranger.post(f"/studio/exams/{exam_id}/attempts/{attempt}/av",
                data={"csrf_token": token(stranger, "/courses"), "kind": "video"}).status_code == 404)
        r = helper.post(f"/studio/exams/{exam_id}/attempts/{attempt}/submit", data={"csrf_token": htok})
        got = db.fetch_all("select status, auto_submitted from exam_attempts where id = :a", {"a": attempt})[0]
        t.check("the supervisor can end an attempt", r.status_code == 302 and got["status"] == "graded" and got["auto_submitted"] == "lecturer")

        t.section("removing")
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "remove_supervisor", "user_id": str(helper_user.id)})
        t.check("removed: 404 again, gone from /supervise", helper.get(results).status_code == 404
                and f"Supervised {run}" not in helper.get("/supervise").get_data(as_text=True)
                and "SUPERVISE (1)" in helper.get("/dashboard").get_data(as_text=True))   # still the later one
        t.check("the other supervisor stays", colleague.get(results).status_code == 200)
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "delete"})
        t.check("deleting the exam removes its supervisors", not db.fetch_all("select 1 from exam_supervisors where exam_id = :x", {"x": exam_id}))
    finally:
        d = {"d": f"%@{DOMAIN}"}
        db.execute(sa.text("delete from exams where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from questions where author_id in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from users where email like :d"), d)
    return t.summary()


if __name__ == "__main__":
    sys.exit(main())
