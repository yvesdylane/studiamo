"""Short answers and essays marked automatically (migration 0025): the marking
rules, the question editor's model answers and key words, an exam where a sure
short answer is marked at once and an unsure one or an essay waits for the
lecturer with a suggested mark, the review the student sees, and create_exam
over MCP with written questions.

    uv run python -m tests.test_written_answers

Runs against the real database in .env. Accounts use @studiamo-test.example
and are deleted at the end with their questions and exams.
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

MODEL = "Encapsulation is bundling data and the methods that act on it in one unit, and hiding the internal details."
KEYWORDS = "bundling* | bundle, grouping\ndata\nmethods* | functions\nhiding* | information hiding, hide"


def main() -> int:
    md_dir = tempfile.mkdtemp(prefix="studiamo-md-")
    os.environ["MARKDOWN_DIR"] = md_dir
    from src.app import create_app
    from src.attempt.AttemptSubmitDto import AnswerSubmit, AttemptSubmit
    from src.attempt.service import Grading
    from src.attempt.service.AttemptService import AttemptService
    from src.attempt.service.TextMarking import MarkingError, close, keywords_text, mark, normalize, parse_keywords, similarity
    from src.exam.dto.ExamDto import ExamCreate
    from src.exam.models.Exam import ExamKind
    from src.exam.service.ExamService import ExamService
    from src.question.dto.QuestionDto import QuestionCreate
    from src.question.models.Question import QuestionType
    from src.question.service.QuestionService import QuestionService
    from src.storage.MarkdownStore import LocalMarkdownStore
    from src.user.dto.UserDto import UserCreate, UserRolesUpdate
    from src.user.models.User import UserRole
    from src.user.service.UserService import UserService

    app = create_app()
    app.extensions["mailer"] = FakeMailer()
    db = app.extensions["db"]
    users, questions, exams = UserService(db), QuestionService(db), ExamService(db)
    attempts = AttemptService(db, LocalMarkdownStore(md_dir))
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
        t.section("the marking rules")
        keys = parse_keywords(KEYWORDS)
        t.check("key word lines: star = important, other ways, weight 1", keys[0] == {
            "label": "bundling", "words": ["bundle", "grouping"], "weight": 1.0, "important": True} and not keys[1]["important"])
        t.check("written back the same way", parse_keywords(keywords_text(keys)) == keys)
        t.check("weights kept", parse_keywords("defines it | encapsulation | 2.5")[0]["weight"] == 2.5)
        for bad in ("a | b | c | d", "word | x | many", "| alone", "x | y | 0", "*** | "):
            try:
                parse_keywords(bad)
                t.check(f"refused: {bad!r}", False)
            except MarkingError:
                t.check(f"refused: {bad!r}", True)
        t.check("accents, capitals and punctuation ignored", normalize("Méthodes, ÉTÉ!") == "methodes ete")
        t.check("small spelling slips forgiven", close("hidding", "hiding") and close("methodes", "methods") and close("bundles", "bundle"))
        t.check("short words and numbers must be exact", not close("ram", "rom") and not close("2024", "2025"))
        t.check("same answer: similarity 1", similarity(MODEL, MODEL) == 1.0)
        t.check("unrelated answer: similarity 0", similarity("I do not know", MODEL) == 0.0)

        good = mark("short_answer", "Bundling data and methods in one object and hiding the details", Decimal(4), [MODEL], keys)
        t.check("good answer: every key word, sure, high mark", good.found == ["bundling", "data", "methods", "hiding"]
                and good.sure and Decimal("3") < good.suggested <= Decimal(4), good)
        t.check("mark = 4 × (0.4 × similarity + 0.6 × key words)",
                good.suggested == (Decimal(4) * Decimal(str(round(0.4 * good.similarity + 0.6, 4)))).quantize(Decimal("0.01")))
        slips = mark("short_answer", "bundels of data and méthodes with information hidding", Decimal(4), [MODEL], keys)
        t.check("other ways to say it and slips count", {"data", "methods", "hiding"} <= set(slips.found), slips.found)
        capped = mark("short_answer", "putting data and methods in one object and hiding the details", Decimal(4), [MODEL], keys)
        t.check("an important key word missing: at most half, left to check",
                capped.missing_important == ["bundling"] and capped.suggested <= 2 and not capped.sure, capped)
        blank = mark("short_answer", "I do not know", Decimal(4), [MODEL], keys)
        t.check("a wrong answer: 0, sure", blank.suggested == 0 and blank.sure)
        only_model = mark("short_answer", "bundling data and methods together", Decimal(2), [MODEL], [])
        t.check("model answer only, half-way: left to check", not only_model.sure)
        t.check("no model answer and no key words: marked by hand", mark("short_answer", "x", Decimal(1), [], []) is None)
        essay = mark("essay", "Encapsulation means bundling. For example a class.", Decimal(10), [],
                     parse_keywords("defines encapsulation | encapsulation | 2\ngives an example | for example, e.g. | 1\ninheritance | | 2"))
        t.check("essay: key points by their marks, always checked", essay.fraction == 3 / 5 and essay.suggested == 6 and not essay.sure
                and essay.word_count == 7, essay)

        t.section("the question editor")
        lec_user, stu_user, stu2_user = account("Wri Lecturer", True), account("Wri Student"), account("Wri Second")
        lec, stu = login(lec_user), login(stu_user)
        ltok = token(lec, "/studio/questions/new?type=short_answer")
        form = lec.get("/studio/questions/new?type=short_answer").get_data(as_text=True)
        t.check("short answer form has model answers and key words", 'name="model_answers"' in form and 'name="keywords"' in form
                and "AUTOMATIC MARKING" in form)
        t.check("essay form asks for key points", "KEY POINTS" in lec.get("/studio/questions/new?type=essay").get_data(as_text=True))
        t.check("multiple choice form has neither", 'name="keywords"' not in lec.get("/studio/questions/new?type=mcq").get_data(as_text=True))
        base = {"csrf_token": ltok, "points": "4", "is_active_sent": "1", "is_active": "on"}
        r = lec.post("/studio/questions/new", data=dict(base, type="short_answer", body_md=f"What is encapsulation? {run}",
                                                         model_answers=f"{MODEL}\r\n\r\nHiding data behind methods.", keywords=KEYWORDS))
        short_id = db.fetch_all("select id from questions where body_md = :b", {"b": f"What is encapsulation? {run}"})[0]["id"]
        q = questions.get(short_id)
        t.check("saved: two model answers, four key words", r.status_code == 302 and len(q.model_answers) == 2
                and [k.label for k in q.keywords] == ["bundling", "data", "methods", "hiding"])
        page = lec.get(f"/studio/questions/{short_id}").get_data(as_text=True)
        t.check("the edit page shows them as typed", "bundling* | bundle, grouping" in page and "Hiding data behind methods." in page)
        r = lec.post("/studio/questions/new", data=dict(base, type="short_answer", body_md=f"bad {run}", keywords="word | x | many"))
        t.check("a bad key word line is explained (400), typed text kept", r.status_code == 400
                and "not a number" in r.get_data(as_text=True) and "word | x | many" in r.get_data(as_text=True))
        lec.post("/studio/questions/new", data=dict(base, type="essay", points="10", body_md=f"Discuss OOP. {run}",
                                                    keywords="defines encapsulation | encapsulation | 2\ngives an example | for example | 1\ninheritance | | 2"))
        essay_id = db.fetch_all("select id from questions where body_md = :b", {"b": f"Discuss OOP. {run}"})[0]["id"]
        t.check("essay saved with its key points", questions.get(essay_id).type == QuestionType.ESSAY
                and len(questions.get(essay_id).keywords) == 3)
        plain = questions.create(QuestionCreate(type=QuestionType.SHORT_ANSWER, body_md=f"Explain. {run}", points=2), author_id=lec_user.id)
        try:
            QuestionCreate(type=QuestionType.MCQ, body_md="x", keywords=[{"label": "a"}], options=[{"label": "a", "is_correct": True}, {"label": "b"}])
            t.check("multiple choice with key words refused", False)
        except ValueError:
            t.check("multiple choice with key words refused", True)

        t.section("an exam with written answers")
        now = datetime.now(UTC)
        exam = exams.create(ExamCreate(course_id=None, title=f"Written {run}", kind=ExamKind.SCHEDULED, max_exp=0,
                                       opens_at=now - timedelta(hours=1), closes_at=now + timedelta(hours=1), duration_minutes=30,
                                       question_ids=[short_id, essay_id, plain.id]), created_by=lec_user.id)
        exams.publish(exam.id)
        started = attempts.start_exam(stu_user.id, exam.id)
        t.check("the student view has no model answers or key words", all(not hasattr(x, "keywords") for x in started.questions))
        take = stu.get(f"/exams/attempts/{started.attempt.id}")
        html = take.get_data(as_text=True)
        t.check("the exam page gives essays a box with a word count", "YOUR ESSAY" in html and f'data-word-count="w{essay_id}"' in html,
                take.status_code)
        result = attempts.submit_exam(started.attempt.id, stu_user.id, AttemptSubmit(answers=[
            AnswerSubmit(question_id=short_id, answer_text="Bundling data and methods in one object and hiding the details"),
            AnswerSubmit(question_id=essay_id, answer_text="Encapsulation means bundling. For example a class."),
            AnswerSubmit(question_id=plain.id, answer_text="Because.")]))
        by_id = {r.question_id: r for r in result.questions}
        t.check("the sure short answer is marked at once", not by_id[short_id].pending_manual and by_id[short_id].points_earned > 3,
                by_id[short_id])
        t.check("the essay and the unkeyed short answer wait", by_id[essay_id].pending_manual and by_id[plain.id].pending_manual)
        record = attempts.read_record("exam", started.attempt.id)
        t.check("record: key words found, closeness, model answer", "Key words found: bundling, data, methods, hiding" in record
                and "Close to the model answer:" in record and "**Model answer:**" in record)
        t.check("record: essay key points and word count", "Key points missing: inheritance" in record and "- Words: 7" in record)
        t.check("suggested mark kept for the lecturer", Grading.suggested_marks(record) == {essay_id: Decimal("6.00")}, record[:200])

        page = lec.get(f"/studio/grade/exam/{started.attempt.id}")
        html = page.get_data(as_text=True)
        t.check("grading page (exam without a course) opens", page.status_code == 200, page.status_code)
        t.check("…prefilled with the suggestion", f'name="points_{essay_id}" value="6"' in html and "suggested: 6" in html)
        t.check("…no machine markers shown", "studiamo:" not in html)
        gtok = token(lec, f"/studio/grade/exam/{started.attempt.id}")
        r = lec.post(f"/studio/grade/exam/{started.attempt.id}", data={"csrf_token": gtok, f"points_{essay_id}": "7", f"points_{plain.id}": "1"})
        a = attempts.get_exam_attempt(started.attempt.id)
        t.check("graded: auto mark + the lecturer's", r.status_code == 302 and a.status.value == "graded"
                and float(a.points_earned) == float(by_id[short_id].points_earned) + 8, (r.status_code, a.points_earned))
        record = attempts.read_record("exam", started.attempt.id)
        t.check("markers cleared after grading", not Grading.suggested_marks(record) and not Grading.pending_ids(record))

        unsure = attempts.start_exam(stu2_user.id, exam.id)
        result = attempts.submit_exam(unsure.attempt.id, stu2_user.id, AttemptSubmit(answers=[
            AnswerSubmit(question_id=short_id, answer_text="putting data and methods in one object and hiding the details")]))
        row = next(r for r in result.questions if r.question_id == short_id)
        t.check("a short answer missing an important key word waits, half marks suggested", row.pending_manual
                and Grading.suggested_marks(attempts.read_record("exam", unsure.attempt.id))[short_id] <= 2)
        t.check("unanswered questions are 0, not waiting", not next(r for r in result.questions if r.question_id == essay_id).pending_manual)

        t.section("create_exam over MCP")
        from src.web.mcp import McpError, _question

        w = _question({"type": "short_answer", "question": "Define RAM.", "model_answers": ["Main memory"],
                       "keywords": [{"label": "memory", "important": True}]}, 1)
        t.check("a short answer with its key words", w.type == QuestionType.SHORT_ANSWER and w.keywords[0].important)
        t.check("an essay", _question({"type": "essay", "question": "Discuss.", "keywords": [{"label": "x", "weight": 3}]}, 2).type
                == QuestionType.ESSAY)
        t.check("multiple choice still works", _question({"question": "2+2?", "options": ["4", "5"], "correct": [0]}, 3).type
                == QuestionType.MCQ)
        for bad in ({"type": "essay", "question": "x", "options": ["a", "b"]}, {"type": "poem", "question": "x"},
                    {"type": "short_answer", "question": "x", "keywords": [{"label": ""}]}):
            try:
                _question(bad, 4)
                t.check(f"refused: {bad}", False)
            except McpError:
                t.check(f"refused: {bad}", True)
    finally:
        d = {"d": f"%@{DOMAIN}"}
        db.execute(sa.text("delete from exams where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from questions where author_id in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from users where email like :d"), d)
    return t.summary()


if __name__ == "__main__":
    sys.exit(main())
