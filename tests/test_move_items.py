"""Admins move an exam to another course (or make it an exam on its own) and a
note to another topic of any course (#23).

    uv run python -m tests.test_move_items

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


def main() -> int:
    os.environ["MARKDOWN_DIR"] = tempfile.mkdtemp(prefix="studiamo-md-")
    from src.app import create_app
    from src.course.dto.CourseDto import CourseCreate
    from src.course.dto.NoteDto import NoteCreate
    from src.course.dto.TopicDto import TopicCreate
    from src.course.service.CourseService import CourseService
    from src.course.service.NoteService import NoteService
    from src.course.service.TopicService import TopicService
    from src.exam.dto.ExamDto import ExamCreate
    from src.exam.models.Exam import ExamKind
    from src.exam.service.ExamErrors import ExamInvalidError
    from src.exam.service.ExamService import ExamService
    from src.progress.service.ProgressService import ProgressService
    from src.question.dto.QuestionDto import QuestionCreate
    from src.question.service.QuestionService import QuestionService
    from src.web.security import SESSION_ADMIN_KEY, SESSION_USER_KEY
    from tests.harness import Checks
    from tests.test_web_auth import DOMAIN, FakeMailer, token

    app = create_app()
    app.config["RATE_LIMITS"] = 0
    app.extensions["mailer"] = FakeMailer()
    db = app.extensions["db"]
    t = Checks()
    run = uuid.uuid4().hex[:6]

    def new_user(name):
        return db.scalar("insert into users (name, email) values (:n, :e) returning id", {"n": name, "e": f"{name.lower()}-{run}@{DOMAIN}"})

    def client(user_id, admin_email=None):
        c = app.test_client()
        with c.session_transaction() as s:
            s[SESSION_USER_KEY] = user_id
            if admin_email:
                s[SESSION_ADMIN_KEY] = admin_email
        return c

    try:
        lecturer, student, admin = new_user("Lia"), new_user("Sol"), new_user("Ama")
        from src.user.dto.UserDto import UserRolesUpdate
        from src.user.models.User import UserRole
        from src.user.service.UserService import UserService

        UserService(db).set_roles(lecturer, UserRolesUpdate(roles=[UserRole.STUDENT, UserRole.LECTURER]))
        app.config["ADMIN_EMAILS"] = frozenset({f"ama-{run}@{DOMAIN}"})
        adm = client(admin, f"ama-{run}@{DOMAIN}")
        lec = client(lecturer)
        courses = CourseService(db)
        c1 = courses.create(CourseCreate(code=f"MVA{run[:4]}".upper(), title="From"), created_by=lecturer)
        c2 = courses.create(CourseCreate(code=f"MVB{run[:4]}".upper(), title="To"), created_by=lecturer)
        t1 = TopicService(db).create(TopicCreate(course_id=c1.id, title="Week 1", position=0))
        t2 = TopicService(db).create(TopicCreate(course_id=c2.id, title="Week 9", position=0))
        q = QuestionService(db).create(QuestionCreate(type="mcq", body_md=f"q {run}", points=1, options=[
            {"label": "a", "is_correct": True}, {"label": "b", "is_correct": False}]), author_id=lecturer)
        now = datetime.now(UTC)
        exam = ExamService(db).create(ExamCreate(title=f"Movable {run}", kind=ExamKind.SCHEDULED, opens_at=now + timedelta(days=1),
                                                 closes_at=now + timedelta(days=1, hours=1), question_ids=[q.id]), created_by=lecturer)

        t.section("exam")
        page = adm.get(f"/studio/exams/{exam.id}").get_data(as_text=True)
        t.check("the admin's exam editor has MOVE with every course", 'id="move"' in page and f"{c2.code} · To" in page)
        tok = token(adm, f"/studio/exams/{exam.id}")
        r = adm.post(f"/studio/exams/{exam.id}", data={"csrf_token": tok, "action": "move", "course_id": str(c2.id)})
        t.check("moved into a course", r.status_code == 302 and ExamService(db).get(exam.id).course_id == c2.id)
        r = adm.post(f"/studio/exams/{exam.id}", data={"csrf_token": tok, "action": "move", "course_id": ""})
        moved = ExamService(db).get(exam.id)
        t.check("made an exam on its own, with a join code", moved.course_id is None and moved.join_code)
        page = lec.get(f"/studio/exams/{exam.id}").get_data(as_text=True)
        t.check("lecturers see no MOVE and cannot post it", 'id="move"' not in page and lec.post(
            f"/studio/exams/{exam.id}", data={"csrf_token": token(lec, f"/studio/exams/{exam.id}"), "action": "move", "course_id": str(c1.id)}
        ).status_code == 404 and ExamService(db).get(exam.id).course_id is None)
        practice = ExamService(db).create(ExamCreate(course_id=c1.id, title="P", kind=ExamKind.SYSTEM, topic_ids=[t1.id]), created_by=lecturer)
        try:
            ExamService(db).move_to_course(practice.id, c2.id)
            t.check("a practice exam cannot move (its topics are its course's)", False)
        except ExamInvalidError:
            t.check("a practice exam cannot move (its topics are its course's)", True)

        t.section("note")
        note = NoteService(db).create(NoteCreate(topic_id=t1.id, title=f"Mobile {run}", md_path=f"notes/{run}.md", position=0, max_exp=10, published=True))
        ProgressService(db).complete_note(student, note.id)
        page = adm.get(f"/studio/notes/{note.id}").get_data(as_text=True)
        t.check("the admin's note editor has MOVE with every topic", "MOVE THIS NOTE TO" in page and "Week 9" in page)
        r = adm.post(f"/studio/notes/{note.id}/move-to", data={"csrf_token": token(adm, f"/studio/notes/{note.id}"), "topic_id": str(t2.id)})
        t.check("moved to a topic of another course", r.status_code == 302 and NoteService(db).get(note.id).topic_id == t2.id)
        t.check("its reader's progress went with it",
                db.scalar("select count(*) from student_completed_notes where note_id = :n and student_id = :s", {"n": note.id, "s": student}) == 1)
        t.check("lecturers cannot move notes (404)", lec.post(f"/studio/notes/{note.id}/move-to",
                data={"csrf_token": token(lec, f"/studio/notes/{note.id}"), "topic_id": str(t1.id)}).status_code == 404)
        t.check("an unknown topic: 404", adm.post(f"/studio/notes/{note.id}/move-to",
                data={"csrf_token": token(adm, f"/studio/notes/{note.id}"), "topic_id": "999999999"}).status_code == 404)
    finally:
        d = {"d": f"%@{DOMAIN}"}
        db.execute(sa.text("delete from exams where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from courses where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from questions where author_id in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from users where email like :d"), d)
    return t.summary()


if __name__ == "__main__":
    sys.exit(main())
