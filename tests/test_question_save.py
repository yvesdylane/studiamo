"""Saving a question in the editor is all or nothing (#78): the text, the
options and the test cases are saved in one transaction, so a refused save
leaves the question exactly as it was.

    uv run python -m tests.test_question_save

Runs against the database in DATABASE_URL; accounts use @studiamo-test.example
and are deleted at the end.
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa

from tests.harness import Checks
from tests.test_web_auth import DOMAIN, FakeMailer, token


def main() -> int:
    from src.app import create_app
    from src.question.dto.QuestionDto import QuestionCreate, QuestionUpdate
    from src.question.dto.QuestionOptionDto import QuestionOptionCreate
    from src.question.service.QuestionService import QuestionService
    from src.user.dto.UserDto import UserCreate, UserRolesUpdate
    from src.user.models.User import UserRole
    from src.user.service.UserService import UserService

    app = create_app()
    app.config["RATE_LIMITS"] = 0
    app.extensions["mailer"] = FakeMailer()
    db = app.extensions["db"]
    users, qs = UserService(db), QuestionService(db)
    t = Checks()
    run = uuid.uuid4().hex[:6]
    pw = "correct-horse-9"
    try:
        u = users.create(UserCreate(name="Lena Lecturer", email=f"lena-{run}@{DOMAIN}", password=pw, accepted_terms=True))
        users.mark_email_verified(u.id, u.email)
        users.set_roles(u.id, UserRolesUpdate(roles=[UserRole.STUDENT, UserRole.LECTURER]))
        q = qs.create(QuestionCreate(type="mcq", body_md=f"Original text {run}", points=2, options=[
            {"label": "Yes", "is_correct": True}, {"label": "No", "is_correct": False}]), author_id=u.id)
        snapshot = lambda: (lambda x: (x.body_md, float(x.points), [(o.id, o.label, o.is_correct) for o in x.options]))(qs.get(q.id))
        before = snapshot()

        t.section("the service")
        refused = None
        try:
            qs.update_with_answers(q.id, QuestionUpdate(body_md=f"Changed text {run}", points=5),
                                   [QuestionOptionCreate(label="Yes", is_correct=False), QuestionOptionCreate(label="No", is_correct=False)], [])
        except Exception as exc:   # noqa: BLE001
            refused = exc
        t.check("no right option: refused", refused is not None)
        t.check("…and nothing was saved: text, points and options as before", snapshot() == before, snapshot())
        qs.update_with_answers(q.id, QuestionUpdate(body_md=f"Changed text {run}", points=5),
                               [QuestionOptionCreate(label="Yes", is_correct=True), QuestionOptionCreate(label="No", is_correct=False)], [])
        after = snapshot()
        t.check("a valid save changes everything at once", after[0] == f"Changed text {run}" and after[1] == 5.0
                and [o[0] for o in after[2]] == [o[0] for o in before[2]], after)

        t.section("the editor")
        c = app.test_client()
        c.post("/login", data={"csrf_token": token(c, "/login"), "email": u.email, "password": pw})
        before = snapshot()
        r = c.post(f"/studio/questions/{q.id}", data={"csrf_token": token(c, f"/studio/questions/{q.id}"), "type": "mcq",
                                                       "body_md": f"Edited in the page {run}", "points": "9",
                                                       "opt_label": ["Yes", "No"]})      # no option ticked right
        t.check("the page says not saved (400)", r.status_code == 400 and "Not saved" in r.get_data(as_text=True), r.status_code)
        t.check("the question text did not change", snapshot() == before, snapshot())
        r = c.post(f"/studio/questions/{q.id}", data={"csrf_token": token(c, f"/studio/questions/{q.id}"), "type": "mcq",
                                                       "body_md": f"Edited in the page {run}", "points": "9",
                                                       "opt_label": ["Yes", "No"], "opt_correct": ["0"]})
        t.check("a valid edit is saved", r.status_code == 302 and snapshot()[0] == f"Edited in the page {run}" and snapshot()[1] == 9.0)
    finally:
        d = {"d": f"%@{DOMAIN}"}
        db.execute(sa.text("delete from questions where author_id in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from users where email like :d"), d)
    return t.summary()


if __name__ == "__main__":
    raise SystemExit(main())
