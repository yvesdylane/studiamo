"""Admins reopen a finished exam (#24): for everyone (new closing time and
attempts) or for chosen people only (extra attempts until their own closing
time), students and guests alike.

    uv run python -m tests.test_reopen_exam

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
    from src.user.dto.UserDto import UserCreate, UserRolesUpdate
    from src.user.models.User import UserRole
    from src.user.service.UserService import UserService
    from src.web.security import SESSION_ADMIN_KEY, SESSION_USER_KEY
    from src.web.studio_tests import to_local
    from tests.harness import Checks
    from tests.test_exam_guard import LINK_RE
    from tests.test_web_auth import DOMAIN, FakeMailer, token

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
        lec_user, ann, bob, adm_user = account("Rea Lecturer", True), account("Ann Again"), account("Bob Before"), account("Ade Admin")
        lec, a, b = login(lec_user), login(ann), login(bob)
        app.config["ADMIN_EMAILS"] = frozenset({adm_user.email})
        adm = app.test_client()
        with adm.session_transaction() as s:
            s[SESSION_USER_KEY], s[SESSION_ADMIN_KEY] = adm_user.id, adm_user.email
        tok = token(lec, "/studio/")
        body = f"9 - 4 = ? {run}"
        lec.post("/studio/questions/new", data={"csrf_token": tok, "type": "mcq", "body_md": body, "points": "1", "opt_label": ["5", "6"], "opt_correct": ["0"]})
        qid = db.fetch_all("select id from questions where body_md = :b", {"b": body})[0]["id"]
        now = datetime.now(UTC)
        r = lec.post("/studio/exams/new", data={"csrf_token": tok, "kind": "scheduled", "title": f"Reopen {run}", "opens_at": to_local(now - timedelta(hours=1)),
                                                "closes_at": to_local(now + timedelta(hours=1)), "duration_minutes": "30", "question_ids": [str(qid)]})
        exam_id = int(re.search(r"/studio/exams/(\d+)", r.headers["Location"]).group(1))
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "publish"})
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "join", "join_enabled": "on", "join_mode": "anyone", "guest_results": "graded"})
        code = db.fetch_all("select join_code from exams where id = :x", {"x": exam_id})[0]["join_code"]

        def take(c):
            c.post("/join", data={"csrf_token": token(c, "/join"), "code": code})
            page = text(c, f"/exams/{exam_id}")
            if "START EXAM" not in page:
                return None
            r = c.post(f"/exams/{exam_id}/start", data={"csrf_token": token(c, f"/exams/{exam_id}")})
            m = re.search(r"/exams/attempts/(\d+)", r.headers.get("Location", ""))
            return int(m.group(1)) if m else None

        def close_it():
            db.execute(sa.text("update exams set opens_at = now() - interval '3 hours', closes_at = now() - interval '1 hour' where id = :x"), {"x": exam_id})

        aid = take(b)
        b.post(f"/exams/attempts/{aid}", data={"csrf_token": token(b, f"/exams/attempts/{aid}")})
        close_it()
        t.section("closed")
        t.check("nobody can start a closed exam", take(a) is None)
        page = text(adm, f"/studio/exams/{exam_id}")
        t.check("the admin's editor has REOPEN", 'id="reopen"' in page and "This exam closed" in page)
        t.check("lecturers have no REOPEN and cannot post it", 'id="reopen"' not in text(lec, f"/studio/exams/{exam_id}")
                and lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "extend", "emails": ann.email,
                                                              "closes_at": to_local(now + timedelta(hours=2))}).status_code == 404)

        t.section("for chosen people")
        atok = token(adm, f"/studio/exams/{exam_id}")
        r = adm.post(f"/studio/exams/{exam_id}", data={"csrf_token": atok, "action": "extend", "emails": f"{ann.email}, {bob.email}\nguest-{run}@{DOMAIN}",
                                                       "extra_attempts": "1", "closes_at": to_local(now + timedelta(hours=2))})
        t.check("saved for three people, and they are emailed", r.status_code == 302 and len(db.fetch_all(
            "select 1 from exam_extensions where exam_id = :x", {"x": exam_id})) == 3 and mailer.to(ann.email) and "reopened for you" in mailer.to(ann.email)[-1].text)
        page = text(a, f"/exams/{exam_id}")
        t.check("Ann sees it reopened for her, with START", "Reopened for you" in page and "START EXAM" in page)
        started = take(a)
        t.check("Ann can sit it", started is not None)
        live = a.get(f"/exams/attempts/{started}/live").get_json()
        t.check("her time is not cut by the old closing time (30 min)", live["remaining"] > 25 * 60, live)
        a.post(f"/exams/attempts/{started}", data={"csrf_token": token(a, f"/exams/attempts/{started}")})
        t.check("Bob (already sat it once) gets one more", take(b) is not None)
        other = login(account("Ola Outside"))
        t.check("someone not chosen still cannot", take(other) is None)
        g = app.test_client()
        g.post("/join", data={"csrf_token": token(g, "/join"), "code": code, "name": "Gus Guest", "email": f"guest-{run}@{DOMAIN}"})
        g.get(next(LINK_RE.search(m.text).group(1) for m in reversed(mailer.to(f"guest-{run}@{DOMAIN}")) if LINK_RE.search(m.text)))
        page = g.get("/join/exam").get_data(as_text=True)
        t.check("a chosen guest can sit it too", "Reopened for you" in page and "START EXAM" in page)
        adm.post(f"/studio/exams/{exam_id}", data={"csrf_token": atok, "action": "unextend", "email": f"guest-{run}@{DOMAIN}"})
        t.check("removing it closes it again for them", "START EXAM" not in g.get("/join/exam").get_data(as_text=True))
        r = adm.post(f"/studio/exams/{exam_id}", data={"csrf_token": atok, "action": "extend", "emails": ann.email, "closes_at": to_local(now - timedelta(hours=1))})
        t.check("a closing time in the past is refused", r.status_code == 400 and "future" in r.get_data(as_text=True))

        t.section("for everyone")
        r = adm.post(f"/studio/exams/{exam_id}", data={"csrf_token": atok, "action": "reopen", "max_attempts": "3", "closes_at": to_local(now + timedelta(hours=3))})
        row = db.fetch_all("select max_attempts, closes_at > now() as open from exams where id = :x", {"x": exam_id})[0]
        t.check("open again with 3 attempts each", r.status_code == 302 and row["open"] and row["max_attempts"] == 3)
        t.check("someone not chosen can now sit it", take(other) is not None)
    finally:
        d = {"d": f"%@{DOMAIN}"}
        db.execute(sa.text("delete from exams where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from questions where author_id in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from users where email like :d"), d)
    return t.summary()


if __name__ == "__main__":
    sys.exit(main())
