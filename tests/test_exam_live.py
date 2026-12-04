"""The live parts of an exam: the time left by the server's clock, answers saved
as the student goes (and graded when the exam ends late or is ended), the
lecturer ending an attempt, and live camera/microphone signalling.
The browser parts are static/js/exam-live.js and exam-watch.js.

    uv run python -m tests.test_exam_live

Runs against the real database in .env; accounts use @studiamo-test.example and
are deleted at the end. Do not run it at the same time as another web test.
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
from tests.test_exam_guard import LINK_RE
from tests.test_web_auth import DOMAIN, FakeMailer, token

SDP = "v=0\r\no=- 1 2 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n"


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

    def row(aid):
        return db.fetch_all("select status, auto_submitted, score_pct, integrity_events, draft_answers, draft_saved_at "
                            "from exam_attempts where id = :a", {"a": aid})[0]

    try:
        lec, other = login(account("Lia Lecturer", True)), login(account("Odo Other", True))
        tok = token(lec, "/studio/")
        qids, right, wrong = [], {}, {}
        for n in (1, 2):
            body = f"{n} + {n} = ? {run}"
            lec.post("/studio/questions/new", data={"csrf_token": tok, "type": "mcq", "body_md": body, "points": "1",
                                                    "opt_label": [str(2 * n), str(2 * n + 1)], "opt_correct": ["0"]})
            q = db.fetch_all("select id from questions where body_md = :b", {"b": body})[0]["id"]
            qids.append(q)
            opts = db.fetch_all("select id, is_correct from question_options where question_id = :q", {"q": q})
            right[q] = next(o["id"] for o in opts if o["is_correct"])
            wrong[q] = next(o["id"] for o in opts if not o["is_correct"])
        now = datetime.now(UTC)
        r = lec.post("/studio/exams/new", data={"csrf_token": tok, "kind": "scheduled", "title": f"Live {run}",
                                                "opens_at": to_local(now - timedelta(hours=2)), "closes_at": to_local(now + timedelta(hours=3)),
                                                "duration_minutes": "35", "question_ids": [str(q) for q in qids]})
        exam_id = int(re.search(r"/studio/exams/(\d+)", r.headers["Location"]).group(1))
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "publish"})
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "join", "join_enabled": "on",
                                                   "join_mode": "anyone", "guest_results": "graded"})
        code = db.fetch_all("select join_code from exams where id = :x", {"x": exam_id})[0]["join_code"]

        def start(c):
            c.post("/join", data={"csrf_token": token(c, "/join"), "code": code})
            r = c.post(f"/exams/{exam_id}/start", data={"csrf_token": token(c, f"/exams/{exam_id}")})
            return int(re.search(r"/exams/attempts/(\d+)", r.headers["Location"]).group(1))

        # ------------------------------------------------------------------
        t.section("the timer counts the server's time left, not the device's clock")
        s1 = login(account("Tess One"))
        a1 = start(s1)
        page = s1.get(f"/exams/attempts/{a1}").get_data(as_text=True)
        m = re.search(r'data-remaining="(\d+)"', page)
        t.check("the page gets the seconds left (35 min)", m and 35 * 60 - 30 <= int(m.group(1)) <= 35 * 60, m and m.group(1))
        t.check("no device-clock deadline any more", "data-deadline" not in page and "performance.now()" in page)
        t.check("live script, its addresses and the camera rule are on the page",
                "exam-live.js" in page and f'data-live-save="/exams/attempts/{a1}/save"' in page
                and f'data-live-status="/exams/attempts/{a1}/live"' in page and "data-av-allow" in page and "red sign" in page)
        st = s1.get(f"/exams/attempts/{a1}/live").get_json()
        t.check("live check: open, time left, nobody watching", st["status"] == "in_progress" and 35 * 60 - 30 <= st["remaining"] <= 35 * 60
                and st["av"] is None, st)

        t.section("answers are saved as the student goes")
        ctok = token(s1, f"/exams/attempts/{a1}")
        r = s1.post(f"/exams/attempts/{a1}/save", data={"csrf_token": ctok, f"q{qids[0]}": str(right[qids[0]]),
                                                        f"q{qids[1]}": str(wrong[qids[1]]), "q999999": "1"})
        d = r.get_json()
        t.check("saved, with the time left", r.status_code == 200 and d["saved"] is True and d["remaining"] > 0, d)
        t.check("kept: only this attempt's questions", sorted(a["question_id"] for a in row(a1)["draft_answers"]) == sorted(qids)
                and row(a1)["draft_saved_at"] is not None)
        t.check("saving needs the CSRF token", s1.post(f"/exams/attempts/{a1}/save", data={f"q{qids[0]}": "1"}).status_code in (400, 403))
        s2 = login(account("Uma Two"))
        t.check("another student cannot save into it (404)", s2.post(f"/exams/attempts/{a1}/save",
                data={"csrf_token": token(s2, "/courses"), f"q{qids[0]}": "1"}).status_code == 404)
        page = s1.get(f"/exams/attempts/{a1}").get_data(as_text=True)
        t.check("a reload fills the saved answers back in", f'value="{right[qids[0]]}" checked' in page
                and f'value="{wrong[qids[1]]}" checked' in page and "Your saved answers are filled in." in page)

        t.section("late: graded on what was saved in time (Therese's case)")
        db.execute(sa.text("update exam_attempts set started_at = now() - interval '38 minutes' where id = :a"), {"a": a1})
        st = s1.get(f"/exams/attempts/{a1}/live").get_json()
        t.check("time left is 0 once the 35 minutes are over", st["remaining"] == 0, st)
        db.execute(sa.text("update exam_attempts set started_at = now() - interval '40 minutes' where id = :a"), {"a": a1})
        r = s1.post(f"/exams/attempts/{a1}/save", data={"csrf_token": ctok, f"q{qids[1]}": str(right[qids[1]])})
        t.check("saving after the deadline (+2 min grace) is refused", r.get_json()["saved"] is False)
        r = s1.post(f"/exams/attempts/{a1}", data={"csrf_token": ctok, f"q{qids[0]}": str(right[qids[0]]),
                                                   f"q{qids[1]}": str(right[qids[1]])})
        got = row(a1)
        t.check("the late submission is graded on the saved answers: 1 of 2", got["status"] == "graded" and float(got["score_pct"]) == 50.0, got)
        t.check("late answers sent with the form do not count", float(got["score_pct"]) != 100.0)
        st = s1.get(f"/exams/attempts/{a1}/live").get_json()
        t.check("after submitting the page is told it is over", st["status"] == "graded" and st["by_lecturer"] is False, st)
        t.check("saving after submitting -> 409", s1.post(f"/exams/attempts/{a1}/save", data={"csrf_token": ctok}).status_code == 409)

        t.section("the lecturer ends an attempt")
        a2 = start(s2)
        tok2 = token(s2, f"/exams/attempts/{a2}")
        s2.post(f"/exams/attempts/{a2}/save", data={"csrf_token": tok2, f"q{qids[0]}": str(right[qids[0]]),
                                                    f"q{qids[1]}": str(right[qids[1]])})
        page = lec.get(f"/studio/exams/{exam_id}/results").get_data(as_text=True)
        t.check("results page: WATCH / LISTEN / BOTH / END NOW on the open attempt", f'data-attempt="{a2}"' in page
                and "LISTEN" in page and "END NOW" in page and f"/studio/exams/{exam_id}/attempts/{a2}/submit" in page
                and "exam-watch.js" in page)
        t.check("another lecturer cannot end it (404)", other.post(f"/studio/exams/{exam_id}/attempts/{a2}/submit",
                data={"csrf_token": token(other, "/studio/")}).status_code == 404)
        r = lec.post(f"/studio/exams/{exam_id}/attempts/{a2}/submit", data={"csrf_token": tok})
        got = row(a2)
        t.check("ended: graded on the saved answers, marked 'lecturer'", r.status_code == 302 and got["status"] == "graded"
                and got["auto_submitted"] == "lecturer" and float(got["score_pct"]) == 100.0
                and got["integrity_events"][-1]["type"] == "auto_submit_lecturer", got)
        st = s2.get(f"/exams/attempts/{a2}/live")
        t.check("the exam page learns it was ended by the lecturer", st.status_code == 200 and st.get_json()["status"] != "in_progress"
                and st.get_json()["by_lecturer"] is True, st.get_json())
        r = s2.get(f"/exams/attempts/{a2}")
        t.check("the student is sent to the result and told why", r.status_code == 302 and
                "Your lecturer ended your exam" in s2.get(r.headers["Location"]).get_data(as_text=True))
        page = lec.get(f"/studio/exams/{exam_id}/results").get_data(as_text=True)
        t.check("results say 'submitted by the lecturer' (not flagged)", "submitted by the lecturer" in page)
        r = lec.post(f"/studio/exams/{exam_id}/attempts/{a2}/submit", data={"csrf_token": tok})
        t.check("ending it twice: nothing happens", r.status_code == 302 and row(a2)["status"] == "graded")

        t.section("live camera / microphone")
        s3 = login(account("Vic Three"))
        a3 = start(s3)
        tok3 = token(s3, f"/exams/attempts/{a3}")
        r = lec.post(f"/studio/exams/{exam_id}/attempts/{a3}/av", data={"csrf_token": tok, "kind": "video"})
        sid = r.get_json()["id"]
        t.check("the lecturer asks for the camera", r.status_code == 200 and r.get_json()["status"] == "requested")
        av = s3.get(f"/exams/attempts/{a3}/live").get_json()["av"]
        t.check("the exam page sees the request", av and av["id"] == sid and av["kind"] == "video" and av["status"] == "requested", av)
        t.check("a bad kind is refused", lec.post(f"/studio/exams/{exam_id}/attempts/{a3}/av",
                data={"csrf_token": tok, "kind": "screen"}).status_code == 409)
        sid = lec.post(f"/studio/exams/{exam_id}/attempts/{a3}/av", data={"csrf_token": tok, "kind": "video"}).get_json()["id"]
        t.check("another lecturer cannot watch (404)", other.post(f"/studio/exams/{exam_id}/attempts/{a3}/av",
                data={"csrf_token": token(other, "/studio/"), "kind": "both"}).status_code == 404
                and other.get(f"/studio/exams/{exam_id}/av/{sid}").status_code == 404)
        t.check("another student cannot answer for them (404)", s2.post(f"/exams/attempts/{a3}/av/{sid}",
                data={"csrf_token": token(s2, "/courses"), "action": "offer", "sdp": SDP}).status_code == 404)
        t.check("not a session description -> refused", s3.post(f"/exams/attempts/{a3}/av/{sid}",
                data={"csrf_token": tok3, "action": "offer", "sdp": "<script>"}).status_code == 409)
        r = s3.post(f"/exams/attempts/{a3}/av/{sid}", data={"csrf_token": tok3, "action": "offer", "sdp": SDP})
        state = lec.get(f"/studio/exams/{exam_id}/av/{sid}").get_json()
        t.check("the student's offer reaches the lecturer", r.status_code == 200 and state["status"] == "offered" and state["offer"] == SDP, state)
        r = lec.post(f"/studio/exams/{exam_id}/av/{sid}/answer", data={"csrf_token": tok, "sdp": SDP})
        av = s3.get(f"/exams/attempts/{a3}/live").get_json()["av"]
        t.check("the lecturer's answer reaches the student", r.status_code == 200 and av["status"] == "answered" and av["answer"] == SDP, av)
        lec.post(f"/studio/exams/{exam_id}/av/{sid}/stop", data={"csrf_token": tok})
        t.check("stop: the exam page turns the camera off", s3.get(f"/exams/attempts/{a3}/live").get_json()["av"] is None)
        sid = lec.post(f"/studio/exams/{exam_id}/attempts/{a3}/av", data={"csrf_token": tok, "kind": "audio"}).get_json()["id"]
        s3.post(f"/exams/attempts/{a3}/av/{sid}", data={"csrf_token": tok3, "action": "fail", "note": "NotAllowedError"})
        state = lec.get(f"/studio/exams/{exam_id}/av/{sid}").get_json()
        t.check("refused on the device: the lecturer sees why", state["status"] == "failed" and state["note"] == "NotAllowedError", state)
        r = s3.post(f"/exams/attempts/{a3}/event", data={"csrf_token": tok3, "event": "av_denied"})
        t.check("refusing the camera is recorded", r.status_code == 200)
        sid = lec.post(f"/studio/exams/{exam_id}/attempts/{a3}/av", data={"csrf_token": tok, "kind": "both"}).get_json()["id"]
        s3.post(f"/exams/attempts/{a3}", data={"csrf_token": tok3})
        t.check("submitting stops live watching", lec.get(f"/studio/exams/{exam_id}/av/{sid}").get_json()["status"] == "stopped")
        t.check("no watching a submitted attempt", lec.post(f"/studio/exams/{exam_id}/attempts/{a3}/av",
                data={"csrf_token": tok, "kind": "video"}).status_code == 409)
        page = lec.get(f"/studio/exams/{exam_id}/results").get_data(as_text=True)
        t.check("refusing the camera is flagged for the lecturer", "refused the camera/microphone" in page)

        t.section("guests")
        g = app.test_client()
        gmail = f"gwen-{run}@{DOMAIN}"
        g.post("/join", data={"csrf_token": token(g, "/join"), "code": code, "name": "Gwen Guest", "email": gmail})
        g.get(LINK_RE.search(mailer.to(gmail)[-1].text).group(1))
        r = g.post("/join/start", data={"csrf_token": token(g, "/join/exam")})
        ga = int(re.search(r"/join/attempt/(\d+)", r.headers["Location"]).group(1))
        page = g.get(f"/join/attempt/{ga}").get_data(as_text=True)
        t.check("guest page counts the server's time too", 'data-remaining="' in page and f'data-live-save="/join/attempt/{ga}/save"' in page)
        gtok = token(g, f"/join/attempt/{ga}")
        r = g.post(f"/join/attempt/{ga}/save", data={"csrf_token": gtok, f"q{qids[0]}": str(right[qids[0]])})
        t.check("guest answers saved", r.get_json()["saved"] is True and len(row(ga)["draft_answers"]) == 1)
        t.check("a stranger cannot read or save a guest's attempt", app.test_client().get(f"/join/attempt/{ga}/live").status_code == 404)
        lec.post(f"/studio/exams/{exam_id}/attempts/{ga}/submit", data={"csrf_token": tok})
        r = g.get(f"/join/attempt/{ga}")
        t.check("guest ended by the lecturer: told why", float(row(ga)["score_pct"]) == 50.0 and r.status_code == 302
                and "Your lecturer ended your exam" in g.get(r.headers["Location"]).get_data(as_text=True))

        t.section("an abandoned attempt is closed on its saved answers")
        s4 = login(account("Wes Four"))
        a4 = start(s4)
        s4.post(f"/exams/attempts/{a4}/save", data={"csrf_token": token(s4, f"/exams/attempts/{a4}"), f"q{qids[1]}": str(right[qids[1]])})
        db.execute(sa.text("update exam_attempts set started_at = now() - interval '50 minutes' where id = :a"), {"a": a4})
        t.check("still open until someone looks", row(a4)["status"] == "in_progress")
        lec.get(f"/studio/exams/{exam_id}/results?stamp=1")
        t.check("the results page closes it, graded on the saved answer: 1 of 2", row(a4)["status"] == "graded" and float(row(a4)["score_pct"]) == 50.0, row(a4))
    finally:
        d = {"d": f"%@{DOMAIN}"}
        db.execute(sa.text("delete from exams where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from questions where author_id in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from users where email like :d"), d)
    return t.summary()


if __name__ == "__main__":
    sys.exit(main())
