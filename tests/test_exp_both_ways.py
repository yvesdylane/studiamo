"""Changing the exp of an exam, exercise or note adjusts what students already
earned, up and down (#22).

    uv run python -m tests.test_exp_both_ways

Runs against the real database in .env; accounts use @studiamo-test.example and
are deleted at the end.
"""

from __future__ import annotations

import os
import sys
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import sqlalchemy as sa


def main() -> int:
    os.environ["MARKDOWN_DIR"] = tempfile.mkdtemp(prefix="studiamo-md-")
    from src.app import create_app
    from src.attempt.AttemptSubmitDto import AnswerSubmit, AttemptSubmit
    from src.attempt.service.AttemptService import AttemptService
    from src.course.dto.CourseDto import CourseCreate
    from src.course.dto.NoteDto import NoteCreate
    from src.course.dto.TopicDto import TopicCreate
    from src.course.service.CourseService import CourseService
    from src.course.service.NoteService import NoteService
    from src.course.service.TopicService import TopicService
    from src.exam.dto.ExamDto import ExamCreate
    from src.exam.models.Exam import ExamKind
    from src.exam.service.ExamService import ExamService
    from src.exercise.dto.ExerciseDto import ExerciseCreate
    from src.exercise.dto.ExerciseQuestionDto import ExerciseQuestionBase
    from src.exercise.service.ExerciseService import ExerciseService
    from src.progress.service.ProgressService import ProgressService
    from src.question.dto.QuestionDto import QuestionCreate
    from src.question.service.QuestionService import QuestionService
    from src.storage.MarkdownStore import LocalMarkdownStore
    from src.web.security import SESSION_ADMIN_KEY, SESSION_USER_KEY
    from tests.harness import Checks
    from tests.test_web_auth import DOMAIN, FakeMailer, token

    app = create_app()
    app.config["RATE_LIMITS"] = 0
    app.extensions["mailer"] = FakeMailer()
    db = app.extensions["db"]
    t = Checks()
    run = uuid.uuid4().hex[:6]
    store = LocalMarkdownStore(tempfile.mkdtemp(prefix="studiamo-rec-"))
    attempts, progress = AttemptService(db, store), ProgressService(db)

    def new_user(name):
        return db.scalar("insert into users (name, email) values (:n, :e) returning id",
                         {"n": name, "e": f"{name.lower()}-{run}@{DOMAIN}"})

    def total(user):
        return db.fetch_all("select total_exp, total_xexp from player_stats where user_id = :u", {"u": user})[0]

    try:
        lecturer, student, admin = new_user("Lex"), new_user("Stu"), new_user("Adm")
        app.config["ADMIN_EMAILS"] = frozenset({f"adm-{run}@{DOMAIN}"})
        adm = app.test_client()
        with adm.session_transaction() as s:
            s[SESSION_USER_KEY], s[SESSION_ADMIN_KEY] = admin, f"adm-{run}@{DOMAIN}"
        course = CourseService(db).create(CourseCreate(code=f"EXP{run[:4]}".upper(), title="Exp"), created_by=lecturer)
        topic = TopicService(db).create(TopicCreate(course_id=course.id, title="T", position=0))
        q1 = QuestionService(db).create(QuestionCreate(type="mcq", body_md=f"a {run}", points=1, options=[
            {"label": "yes", "is_correct": True}, {"label": "no", "is_correct": False}]), author_id=lecturer)
        q2 = QuestionService(db).create(QuestionCreate(type="mcq", body_md=f"b {run}", points=1, options=[
            {"label": "yes", "is_correct": True}, {"label": "no", "is_correct": False}]), author_id=lecturer)

        def answer(q, right):
            o = next(x for x in q.options if x.is_correct == right)
            return AnswerSubmit(question_id=q.id, selected_option_ids=[o.id])

        t.section("exam")
        now = datetime.now(UTC)
        exam = ExamService(db).create(ExamCreate(course_id=course.id, title="E", kind=ExamKind.SCHEDULED, opens_at=now - timedelta(hours=1),
                                                 closes_at=now + timedelta(hours=1), question_ids=[q1.id, q2.id]), created_by=lecturer)
        ExamService(db).publish(exam.id)
        progress.set_exam_exp(exam.id, 100)
        started = attempts.start_exam(student, exam.id)
        attempts.submit_exam(started.attempt.id, student, AttemptSubmit(answers=[answer(q1, True), answer(q2, False)]))
        before = total(student)
        t.check("50% at 100 exp: 50 exp", progress.exam_marks(student)[0].exp_earned == 50)
        changed = progress.set_exam_exp(exam.id, 40)
        mark = progress.exam_marks(student)[0]
        t.check("lowered to 40: 20 exp, 30 taken back", changed == 1 and mark.exp_earned == 20 and total(student)["total_exp"] == before["total_exp"] - 30)
        progress.set_exam_exp(exam.id, 100)
        t.check("raised to 100 again: 50", progress.exam_marks(student)[0].exp_earned == 50 and total(student)["total_exp"] == before["total_exp"])
        t.check("same value again: nobody changes", progress.set_exam_exp(exam.id, 100) == 0)

        t.section("exercise")
        ex = ExerciseService(db).create(ExerciseCreate(topic_id=topic.id, title="X", max_exp=20, retake_decay=0.5, published=True,
                                                       questions=[ExerciseQuestionBase(question_id=q1.id, position=0)]))
        for right in (True, True):
            s = attempts.start_exercise(student, ex.id)
            attempts.submit_exercise(s.attempt.id, student, AttemptSubmit(answers=[answer(q1, right)]))
        t.check("20 + 10 (retry half) = 30 exp", progress.exercise_mark(student, ex.id).exp_earned == 30)
        before = total(student)
        tok = token(adm, f"/studio/exercises/{ex.id}")
        r = adm.post(f"/studio/exercises/{ex.id}", data={"csrf_token": tok, "action": "save", "title": "X", "retake_decay": "0.5", "max_exp": "8"})
        t.check("the admin lowers it to 8 in the editor: 8 + 4 = 12", r.status_code == 302 and progress.exercise_mark(student, ex.id).exp_earned == 12
                and total(student)["total_exp"] == before["total_exp"] - 18)
        t.check("and is told how many students changed", "was updated" in adm.get(r.headers["Location"]).get_data(as_text=True))

        t.section("note")
        note = NoteService(db).create(NoteCreate(topic_id=topic.id, title="N", md_path=f"notes/{run}.md", position=0, max_exp=20, published=True))
        progress.complete_note(student, note.id)
        before = total(student)
        tok = token(adm, f"/studio/notes/{note.id}")
        adm.post(f"/studio/notes/{note.id}", data={"csrf_token": tok, "title": "N", "body": "# N", "max_exp": "5", "published": "on"})
        got = db.fetch_all("select exp_awarded, xexp_awarded from student_completed_notes where note_id = :n", {"n": note.id})[0]
        t.check("a read note lowered from 20 to 5: 15 taken back", got["exp_awarded"] == 5 and total(student)["total_exp"] == before["total_exp"] - 15, got)
        t.check("Xexp follows too", total(student)["total_xexp"] < before["total_xexp"])
        progress.reprice_note(note.id)
        t.check("repricing again changes nothing", progress.reprice_note(note.id) == 0 and total(student)["total_exp"] == before["total_exp"] - 15)
        neg = db.fetch_all("select count(*) n from exp_ledger where student_id = :s and amount < 0", {"s": student})[0]["n"]
        t.check("each decrease is a line in the exp history", neg == 3, neg)
        t.check("totals never go below zero", total(student)["total_exp"] >= 0 and Decimal(total(student)["total_xexp"]) >= 0)
    finally:
        d = {"d": f"%@{DOMAIN}"}
        db.execute(sa.text("delete from courses where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from exams where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from questions where author_id in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from users where email like :d"), d)
    return t.summary()


if __name__ == "__main__":
    sys.exit(main())
