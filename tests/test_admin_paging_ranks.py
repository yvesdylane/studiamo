"""Pages on long lists (#15), the admin split into sections (#16), lecturers
proposing exp (#17) and the leaderboard by rank, with rank colours (#18).

    uv run python -m tests.test_admin_paging_ranks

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
    from src.question.dto.QuestionDto import QuestionCreate
    from src.question.service.QuestionService import QuestionService
    from src.user.dto.UserDto import UserCreate, UserRolesUpdate
    from src.user.models.User import UserRole
    from src.user.service.UserService import UserService
    from src.web.rank_colors import rank_colors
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

    def login(user, admin=False):
        c = app.test_client()
        if admin:    # an admin session, as after Google sign-in with an ADMIN_EMAILS address
            with c.session_transaction() as s:
                s[SESSION_USER_KEY] = user.id
                s[SESSION_ADMIN_KEY] = user.email
            return c
        c.post("/login", data={"csrf_token": token(c, "/login"), "email": user.email, "password": pw})
        return c

    def text(c, path):
        return c.get(path).get_data(as_text=True)

    try:
        lec_user, adm_user = account("Pia Pager", True), account("Ari Admin")
        app.config["ADMIN_EMAILS"] = frozenset({adm_user.email})
        lec, adm = login(lec_user), login(adm_user, admin=True)

        # ---------------------------------------------------------------- #15
        t.section("question bank in pages")
        qs = QuestionService(db)
        for n in range(55):
            qs.create(QuestionCreate(type="mcq", body_md=f"Paged {n} {run}", points=1,
                                     options=[{"label": "a", "is_correct": True}, {"label": "b", "is_correct": False}]), author_id=lec_user.id)
        page1 = text(lec, "/studio/questions?type=mcq")
        t.check("page 1: 50 of 55, with links", "1–50 of 55" in page1 and "NEXT »" in page1 and "55 questions" in page1)
        t.check("page links keep the filter", "/studio/questions?type=mcq&amp;page=2" in page1 or "/studio/questions?type=mcq&page=2" in page1)
        page2 = text(lec, "/studio/questions?type=mcq&page=2")
        t.check("page 2: the other 5", "51–55 of 55" in page2 and page2.count(f" {run}</a>") == 5 and "« PREVIOUS" in page2)
        t.check("a page past the end shows the last one", "51–55 of 55" in text(lec, "/studio/questions?type=mcq&page=99"))
        t.check("the service counts with the same filters", qs.count(author_id=lec_user.id) == 55)

        # ---------------------------------------------------------------- #16
        t.section("admin sections")
        overview = text(adm, "/admin/")
        t.check("overview links to every section", all(u in overview for u in (
            "/admin/review", "/admin/exam-exp", "/admin/lecturers", "/admin/users", "/admin/catalogue", "/admin/bank")))
        for path in ("/admin/review", "/admin/exam-exp", "/admin/lecturers", "/admin/users", "/admin/catalogue", "/admin/bank"):
            page = adm.get(path)
            t.check(f"{path}: opens with the menu, current section marked", page.status_code == 200
                    and 'class="sidenav" aria-label="Admin"' in page.get_data(as_text=True) and f'href="{path}" aria-current="page"' in page.get_data(as_text=True))
        t.check("lecturers cannot open them (404)", all(lec.get(p).status_code == 404 for p in ("/admin/", "/admin/users", "/admin/exam-exp")))
        found = text(adm, f"/admin/users?q=piapager-{run}")
        rows = found[found.find("<tbody"):found.find("</tbody")]
        t.check("user search", lec_user.email in rows and adm_user.email not in rows)

        # ---------------------------------------------------------------- #17
        t.section("lecturers propose the exp; admins set it")
        tok = token(lec, "/studio/")
        qid = db.fetch_all("select id from questions where author_id = :u limit 1", {"u": lec_user.id})[0]["id"]
        now = datetime.now(UTC)
        r = lec.post("/studio/exams/new", data={"csrf_token": tok, "kind": "scheduled", "title": f"Proposed {run}",
                                                "opens_at": to_local(now + timedelta(hours=1)), "closes_at": to_local(now + timedelta(hours=3)),
                                                "duration_minutes": "30", "question_ids": [str(qid)], "proposed_exp": "150", "max_exp": "999"})
        exam_id = int(re.search(r"/studio/exams/(\d+)", r.headers["Location"]).group(1))
        row = db.fetch_all("select max_exp, proposed_exp, exp_set_at from exams where id = :x", {"x": exam_id})[0]
        t.check("the proposal is kept; the lecturer's max_exp is ignored", row["proposed_exp"] == 150 and row["max_exp"] == 0 and row["exp_set_at"] is None, row)
        page = text(lec, f"/studio/exams/{exam_id}")
        t.check("the lecturer's form: PROPOSED EXP, no EXP field", 'name="proposed_exp"' in page and 'value="150"' in page and 'name="max_exp"' not in page)
        lec.post(f"/studio/exams/{exam_id}", data={"csrf_token": tok, "action": "save", "title": f"Proposed {run}", "kind": "scheduled",
                                                   "opens_at": to_local(now + timedelta(hours=1)), "closes_at": to_local(now + timedelta(hours=3)),
                                                   "duration_minutes": "30", "question_ids": [str(qid)], "proposed_exp": "120"})
        t.check("changing the proposal", db.fetch_all("select proposed_exp from exams where id = :x", {"x": exam_id})[0]["proposed_exp"] == 120)
        listed = ""
        for n in range(1, 40):
            listed = text(adm, f"/admin/exam-exp?page={n}")
            if f"Proposed {run}" in listed:
                break
        mine = listed[listed.index(f"Proposed {run}"):]
        t.check("the admin sees the proposal, prefilled", "the lecturer proposes 120" in mine and re.search(r'name="max_exp"[^>]*value="120"', mine))
        t.check("the admin's exam editor shows it too", "the lecturer proposes 120" in text(adm, f"/studio/exams/{exam_id}"))

        # ---------------------------------------------------------------- #18
        t.section("leaderboard by rank, coloured")
        hi, lo = account("Hana High Rank"), account("Lou Lots Of Exp")
        db.execute(sa.text("update player_stats set rank_level = 33, total_xexp = 5000, total_exp = 10 where user_id = :u"), {"u": hi.id})
        db.execute(sa.text("update player_stats set rank_level = 0, total_xexp = 0, total_exp = 999999 where user_id = :u"), {"u": lo.id})
        board = text(lec, "/leaderboard")
        t.check("a high rank comes before a lot of exp", "Hana High Rank" in board and
                ("Lou Lots Of Exp" not in board or board.index("Hana High Rank") < board.index("Lou Lots Of Exp")))
        from src.player.service.PlayerService import PlayerService

        players = PlayerService(db)
        t.check("positions follow the rank", players.position_of(hi.id) < players.position_of(lo.id))
        t.check("the rank tag is coloured", f'style="{"background:" + rank_colors("S4")["bg"]}' in board)
        t.check("a legend of the 35 colours", board.count("min-width:2.4em") == 35)
        f = [rank_colors(f"F{n}")["bg"] for n in range(1, 6)]
        t.check("same letter, 5 different shades; letters differ", len(set(f)) == 5 and rank_colors("F1")["bg"] != rank_colors("E1")["bg"])
        t.check("the profile says 'by rank' and colours the rank card", "by rank" in text(lec, f"/users/{hi.id}")
                and rank_colors("S4")["bg"] in text(lec, f"/users/{hi.id}"))

        def contrast(c):
            def lum(h):
                rgb = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
                rgb = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb]
                return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
            a, b = sorted((lum(c["bg"]), lum(c["fg"])), reverse=True)
            return (a + 0.05) / (b + 0.05)
        worst = min(contrast(rank_colors(f"{L}{n}")) for L in "FEDCBAS" for n in range(1, 6))
        t.check("every rank's text is readable (contrast at least 4.5:1)", worst >= 4.5, round(worst, 2))
    finally:
        d = {"d": f"%@{DOMAIN}"}
        db.execute(sa.text("delete from exams where created_by in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from questions where author_id in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from users where email like :d"), d)
    return t.summary()


if __name__ == "__main__":
    sys.exit(main())
