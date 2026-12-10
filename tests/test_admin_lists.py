"""The admin's Exams and Notes pages (#20): every exam and note on Studiamo,
searchable, filtered, in pages, with links to edit them.

    uv run python -m tests.test_admin_lists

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
    from src.course.dto.CourseDto import CourseCreate
    from src.course.dto.NoteDto import NoteCreate
    from src.course.dto.TopicDto import TopicCreate
    from src.course.service.CourseService import CourseService
    from src.course.service.NoteService import NoteService
    from src.course.service.TopicService import TopicService
    from src.user.dto.UserDto import UserCreate, UserRolesUpdate
    from src.user.models.User import UserRole
    from src.user.service.UserService import UserService
    from src.web.security import SESSION_ADMIN_KEY, SESSION_USER_KEY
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

    def text(c, path):
        return c.get(path).get_data(as_text=True)

    try:
        lec_user, other_user, adm_user = account("Lina Listed", True), account("Omar Other", True), account("Abe Admin")
        app.config["ADMIN_EMAILS"] = frozenset({adm_user.email})
        lec = app.test_client()
        lec.post("/login", data={"csrf_token": token(lec, "/login"), "email": lec_user.email, "password": pw})
        adm = app.test_client()
        with adm.session_transaction() as s:
            s[SESSION_USER_KEY], s[SESSION_ADMIN_KEY] = adm_user.id, adm_user.email

        course = CourseService(db).create(CourseCreate(code=f"LST{run[:4]}".upper(), title=f"Listing {run}"), created_by=other_user.id)
        topic = TopicService(db).create(TopicCreate(course_id=course.id, title="Week 1", position=0))
        note_ids = [NoteService(db).create(NoteCreate(topic_id=topic.id, title=f"Note {i} {run}", md_path=f"notes/{course.id}/{run}{i}.md",
                                                      position=i)).id for i in range(3)]
        tok = token(lec, "/studio/")
        body = f"1 + 1 = ? {run}"
        lec.post("/studio/questions/new", data={"csrf_token": tok, "type": "mcq", "body_md": body, "points": "1",
                                                "opt_label": ["2", "3"], "opt_correct": ["0"]})
        qid = db.fetch_all("select id from questions where body_md = :b", {"b": body})[0]["id"]
        now = datetime.now(UTC)

        def exam(title, opens, closes):
            r = lec.post("/studio/exams/new", data={"csrf_token": tok, "kind": "scheduled", "title": title, "opens_at": to_local(opens),
                                                    "closes_at": to_local(closes), "duration_minutes": "30", "question_ids": [str(qid)]})
            return int(re.search(r"/studio/exams/(\d+)", r.headers["Location"]).group(1))

        running = exam(f"Running {run}", now - timedelta(hours=1), now + timedelta(hours=1))
        upcoming = exam(f"Upcoming {run}", now + timedelta(days=1), now + timedelta(days=1, hours=2))
        closed = exam(f"Closed {run}", now - timedelta(days=2), now - timedelta(days=2) + timedelta(hours=2))

        t.section("every exam")
        page = text(adm, f"/admin/exams?q={run}")
        t.check("search finds the lecturer's three exams", all(f"{w} {run}" in page for w in ("Running", "Upcoming", "Closed")))
        t.check("each with edit and results links", f"/studio/exams/{running}" in page and f"/studio/exams/{closed}/results" in page)
        t.check("states shown", "RUNNING" in page and "UPCOMING" in page and "CLOSED" in page and "DRAFT" in page)
        only = text(adm, f"/admin/exams?q={run}&state=running")
        t.check("filter: running now", f"Running {run}" in only and f"Closed {run}" not in only)
        t.check("search by the lecturer's name", f"Upcoming {run}" in text(adm, "/admin/exams?q=lina+listed"))
        t.check("the admin can open any of them to edit", adm.get(f"/studio/exams/{upcoming}").status_code == 200)
        t.check("lecturers cannot open the list (404)", lec.get("/admin/exams").status_code == 404)

        t.section("every note")
        page = text(adm, f"/admin/notes?q={run}")
        t.check("all notes of a course the admin did not write", all(f"Note {i} {run}" in page for i in range(3)))
        t.check("edit and read links", f"/studio/notes/{note_ids[0]}" in page and f"/notes/{note_ids[0]}" in page)
        t.check("filter by course", f"Note 1 {run}" in text(adm, f"/admin/notes?course={course.id}"))
        t.check("filter by review status", f"Note 1 {run}" not in text(adm, f"/admin/notes?q={run}&status=approved"))
        t.check("the admin can open any note to edit", adm.get(f"/studio/notes/{note_ids[2]}").status_code == 200)
        t.check("the admin menu has EXAMS and NOTES", "/admin/exams" in text(adm, "/admin/") and "/admin/notes" in text(adm, "/admin/"))
        t.check("lecturers cannot open the notes list (404)", lec.get("/admin/notes").status_code == 404)
    finally:
        d = {"d": f"%@{DOMAIN}"}
        db.execute(sa.text("delete from exams where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from courses where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from questions where author_id in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from users where email like :d"), d)
    return t.summary()


if __name__ == "__main__":
    sys.exit(main())
