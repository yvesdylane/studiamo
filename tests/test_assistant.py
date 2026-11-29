"""The Studio assistant: the page, the tool calls it makes as the lecturer, and
the conversation sent to the AI. The AI itself is replaced by a script (no key
is used and nothing is billed).

    uv run python -m tests.test_assistant

Runs against the database in .env; accounts use @studiamo-test.example and are
deleted at the end. Do not run it at the same time as another web test.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import uuid

import sqlalchemy as sa

from tests.harness import Checks
from tests.test_web_auth import DOMAIN


def main() -> int:
    os.environ["MARKDOWN_DIR"] = tempfile.mkdtemp(prefix="studiamo-md-")
    from src.ai import assistant
    from src.ai.UserAiKey import UserAiKey
    from src.app import create_app
    from src.ai.assistant import Message, _history
    from src.course.dto.CourseDto import CourseCreate
    from src.course.dto.NoteDto import NoteCreate
    from src.course.dto.TopicDto import TopicCreate
    from src.user.dto.UserDto import UserCreate, UserRolesUpdate
    from src.user.models.User import UserRole
    from src.user.service.UserService import UserService
    from src.web import deps
    from src.web.security import SESSION_USER_KEY

    app = create_app()
    app.config["CSRF_DISABLED"] = True
    db = app.extensions["db"]
    users = UserService(db)
    t = Checks()
    run = uuid.uuid4().hex[:6]

    def account(name, lecturer=False):
        u = users.create(UserCreate(name=name, email=f"{name.lower().replace(' ', '')}-{run}@{DOMAIN}", password="correct-horse-9", accepted_terms=True))
        users.mark_email_verified(u.id, u.email)
        if lecturer:
            users.set_roles(u.id, UserRolesUpdate(roles=[UserRole.STUDENT, UserRole.LECTURER]))
        return users.get(u.id)

    def client_for(user):
        c = app.test_client()
        with c.session_transaction() as s:
            s[SESSION_USER_KEY] = user.id
        return c

    def fake_key(user_id):
        with app.app_context():
            conv = deps.converter()
        with db.session() as session:
            session.add(UserAiKey(user_id=user_id, provider="anthropic", model="claude-opus-5-5", models=["claude-opus-5-5"],
                                  key_encrypted=conv._fernet.encrypt(b"sk-ant-test").decode(), key_hint="…test"))

    seen = {}

    def scripted(p, key, model, context, turns, tools, run_tool):
        """Plays the AI: lists the courses, reads the note, creates an exam."""
        seen.update(key=key, model=model, context=context, turns=turns, tools=[x["name"] for x in tools])
        courses = json.loads(run_tool("list_courses", {})[0])
        note_id = courses[0]["topics"][0]["notes"][0]["note_id"]
        note = json.loads(run_tool("read_note", {"note_id": note_id})[0])
        seen["note_text"] = note["markdown"]
        seen["foreign"] = run_tool("read_note", {"note_id": other_note_id})
        seen["unknown"] = run_tool("delete_everything", {})
        out, err = run_tool("create_exam", {"title": f"Recursion quiz {run}", "publish": False, "opens_in_minutes": 60,
                                            "questions": [{"question": "What stops a recursion?", "options": ["A base case", "A loop"],
                                                           "correct": [0]}]})
        seen["exam"] = json.loads(out)
        return "I made a draft exam with 1 question."

    try:
        lec, other, student = account("Lea Lecturer", True), account("Olga Other", True), account("Sam Student")
        with app.app_context():
            course = deps.courses().create(CourseCreate(code=f"R{run}", title="Recursion"), created_by=lec.id)
            topic = deps.topics().create(TopicCreate(course_id=course.id, title="Week 1", position=0))
            note = deps.notes().create(NoteCreate(topic_id=topic.id, title="Base cases", position=0, md_path=f"notes/{course.id}/{run}.md"))
            deps.notes().save_content(note.id, f"# Base cases {run}\n\nA recursion stops at its base case.\n")
            ocourse = deps.courses().create(CourseCreate(code=f"O{run}", title="Other"), created_by=other.id)
            otopic = deps.topics().create(TopicCreate(course_id=ocourse.id, title="W", position=0))
            other_note_id = deps.notes().create(NoteCreate(topic_id=otopic.id, title="Secret", position=0, md_path=f"notes/{ocourse.id}/{run}.md")).id

        t.section("the page")
        page = client_for(lec).get("/studio/assistant").get_data(as_text=True)
        t.check("without a key it asks for one", "Add an API key" in page and 'id="ask-text"' not in page)
        t.check("students cannot open it", client_for(student).get("/studio/assistant").status_code == 404)
        r = client_for(student).post("/studio/assistant", json={"message": "hi"})
        t.check("students cannot post to it", r.status_code == 404, r.status_code)
        r = client_for(lec).post("/studio/assistant", json={"message": "hi"})
        t.check("no key: a clear error", r.status_code == 400 and "API key" in r.get_json()["error"], r.get_json())
        fake_key(lec.id)
        page = client_for(lec).get("/studio/assistant").get_data(as_text=True)
        t.check("with a key: the chat", 'id="ask-text"' in page and "assistant.js" in page)
        t.check("Studio links to it", "/studio/assistant" in client_for(lec).get("/studio/").get_data(as_text=True))
        r = client_for(lec).post("/studio/assistant", json={"message": "   "})
        t.check("empty message refused", r.status_code == 400, r.status_code)

        t.section("a message")
        assistant.LOOPS["anthropic"] = scripted
        r = client_for(lec).post("/studio/assistant", json={
            "message": "Make an exam from my note on base cases",
            "history": [{"role": "assistant", "text": "stray"}, {"role": "user", "text": "Hello"}, {"role": "assistant", "text": "Hi!"}]})
        data = r.get_json()
        t.check("answered", r.status_code == 200 and data["reply"].startswith("I made"), data)
        t.check("the saved key and model are used", seen["key"] == "sk-ant-test" and seen["model"] == "claude-opus-5-5")
        t.check("the lecturer's name and the time are given", "Lea Lecturer" in seen["context"] and "Now:" in seen["context"])
        t.check("history starts with the user and ends with the new message",
                [m.role for m in seen["turns"]] == ["user", "assistant", "user"] and seen["turns"][-1].text.startswith("Make an exam"),
                [(m.role, m.text) for m in seen["turns"]])
        t.check("only the MCP tools", set(seen["tools"]) >= {"list_courses", "read_note", "create_exam"} and "delete_everything" not in seen["tools"])
        t.check("it read the lecturer's note", f"Base cases {run}" in seen["note_text"])
        t.check("another lecturer's note is refused", seen["foreign"][1] is True and "not one of your courses" in seen["foreign"][0], seen["foreign"])
        t.check("unknown tools are refused", seen["unknown"][1] is True)
        exam = seen["exam"]
        with db.engine.connect() as conn:
            row = conn.execute(sa.text("select created_by, published, max_exp, exp_set_at from exams where id = :x"), {"x": exam["exam_id"]}).first()
        t.check("the exam belongs to the lecturer, unpublished, exp not set", tuple(row) == (lec.id, False, 0, None), row)
        t.check("a link to the exam is shown", data["actions"] and f"/exams/{exam['exam_id']}" in data["actions"][0]["url"]
                and "draft" in data["actions"][0]["label"], data["actions"])

        t.section("conversation clean-up")
        turns = _history([Message("user", "a"), Message("user", "b"), Message("assistant", "c")], "d")
        t.check("same roles merged, alternating", [(m.role, m.text) for m in turns] == [("user", "a\n\nb"), ("assistant", "c"), ("user", "d")],
                [(m.role, m.text) for m in turns])
    finally:
        d = {"d": f"%-{run}@{DOMAIN}"}
        db.execute(sa.text("delete from exams where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from questions where author_id in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from courses where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from users where email like :d"), d)
    return t.summary()


if __name__ == "__main__":
    sys.exit(main())
