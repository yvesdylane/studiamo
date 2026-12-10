"""The catalogue of official exams and the question bank's exam tags (migration 0024):
admins edit exams > levels > subjects > papers; lecturers tag questions with a
subject, paper, section, year and source; past-paper and AI-drafted questions
wait for an admin; the bank filters by all of it; "fits this paper" checks.

    uv run python -m tests.test_catalog

Runs against the real database in .env. Accounts use @studiamo-test.example and
the test exam uses the code TEST-<run>; both are deleted at the end.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
import uuid

import sqlalchemy as sa

from tests.harness import Checks
from tests.test_web_auth import DOMAIN, FakeGoogle, FakeMailer, token, via_google


def main() -> int:
    os.environ["MARKDOWN_DIR"] = tempfile.mkdtemp(prefix="studiamo-md-")
    from src.app import create_app
    from src.catalog.service.CatalogService import CatalogError, CatalogService, fits, parse_sections
    from src.user.dto.UserDto import UserCreate, UserRolesUpdate
    from src.user.models.User import UserRole
    from src.user.service.UserService import UserService
    from src.web.google import GoogleProfile

    app = create_app()
    app.extensions["mailer"] = FakeMailer()
    fake = FakeGoogle()
    app.extensions["google"] = fake
    db = app.extensions["db"]
    users = UserService(db)
    catalog = CatalogService(db)
    t = Checks()
    run = uuid.uuid4().hex[:6]
    code = f"TEST-{run}".upper()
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

    def question(qid):
        return db.fetch_all("select subject_id, paper_id, section, exam_year, source, bank_status, bank_comment from questions where id = :i", {"i": qid})[0]

    try:
        t.section("seeded catalogue")
        tree = catalog.tree()
        codes = {e.code for e in tree}
        t.check("the official exams are there", {"GCE-OL", "GCE-AL", "HND", "BEPC", "PROBATOIRE", "BAC"} <= codes, codes)
        hnd = next(e for e in tree if e.code == "HND")
        t.check("HND Software Engineering with its subjects", any(l.name == "Software Engineering" and len(l.subjects) >= 4 for l in hnd.levels))
        bac = next(e for e in tree if e.code == "BAC")
        t.check("Bac is marked out of 20 with mentions", bac.grading.get("kind") == "out_of_20" and bac.grading.get("mentions"))

        t.section("sections")
        t.check("one per line: name | type | questions", parse_sections("Section A | MCQ | 50\n\nSection B | short answer") ==
                [{"name": "Section A", "type": "mcq", "questions": 50}, {"name": "Section B", "type": "short_answer", "questions": None}])
        for bad in ("Section A | poem", "Section A | mcq | many", " | mcq"):
            try:
                parse_sections(bad)
                t.check(f"refused: {bad!r}", False)
            except CatalogError:
                t.check(f"refused: {bad!r}", True)

        t.section("admins edit the catalogue")
        boss = account("Boss Admin")
        app.config["ADMIN_EMAILS"] = frozenset({boss.email})
        adm = app.test_client()
        via_google(adm, fake, GoogleProfile(sub=f"g-{run}-boss", email=boss.email, email_verified=True, name="Boss"))
        lec_user, other_user, stu_user = account("Lea Lecturer", True), account("Odo Other", True), account("Sid Student")
        lec, other, stu = login(lec_user), login(other_user), login(stu_user)
        page = adm.get("/admin/catalogue").get_data(as_text=True)
        t.check("catalogue page lists the exams", "GCE Advanced Level" in page and "Software Engineering" in page)
        t.check("lecturers and students cannot open it (404)", lec.get("/admin/catalogue").status_code == 404 and stu.get("/admin/catalogue").status_code == 404)
        atok = token(adm, "/admin/catalogue/exam/new")
        r = adm.post("/admin/catalogue/exam/new", data={"csrf_token": atok, "name": f"Test exam {run}", "code": code.lower(), "language": "both"})
        exam_id = db.fetch_all("select id from official_exams where code = :c", {"c": code})[0]["id"]
        t.check("exam created, its code in capitals", r.status_code == 302)
        r = adm.post("/admin/catalogue/exam/new", data={"csrf_token": atok, "name": "Again", "code": code, "language": "en"})
        t.check("the same code twice -> explained (400)", r.status_code == 400 and "taken" in r.get_data(as_text=True))
        adm.post(f"/admin/catalogue/level/new?parent={exam_id}", data={"csrf_token": atok, "name": "Computing", "parent": str(exam_id)})
        level_id = db.fetch_all("select id from official_levels where exam_id = :e", {"e": exam_id})[0]["id"]
        adm.post(f"/admin/catalogue/subject/new?parent={level_id}", data={"csrf_token": atok, "name": "Programming", "parent": str(level_id)})
        subject_id = db.fetch_all("select id from official_subjects where level_id = :l", {"l": level_id})[0]["id"]
        r = adm.post(f"/admin/catalogue/paper/new?parent={subject_id}", data={
            "csrf_token": atok, "parent": str(subject_id), "name": "Paper 1", "duration_minutes": "90", "question_count": "50",
            "mcq_options": "4", "sections": "Section A | mcq | 40\nSection B | short_answer | 10", "instructions": "Answer all."})
        paper = db.fetch_all("select * from official_papers where subject_id = :s", {"s": subject_id})[0]
        t.check("paper saved with its time, count, options and sections", r.status_code == 302 and paper["duration_minutes"] == 90
                and paper["mcq_options"] == 4 and [s["name"] for s in paper["sections"]] == ["Section A", "Section B"])
        r = adm.post(f"/admin/catalogue/paper/{paper['id']}", data={"csrf_token": atok, "name": "Paper 1", "mcq_options": "11"})
        t.check("11 options refused (400)", r.status_code == 400 and "between 2 and 10" in r.get_data(as_text=True))
        t.check("the edit page shows the sections as lines", "Section A | mcq | 40" in adm.get(f"/admin/catalogue/paper/{paper['id']}").get_data(as_text=True))
        t.check("a subject under another exam cannot be made through a wrong parent (404)",
                adm.post("/admin/catalogue/subject/new?parent=999999", data={"csrf_token": atok, "name": "X", "parent": "999999"}).status_code == 404)

        t.section("lecturers tag questions")
        ltok = token(lec, "/studio/questions/new")
        form = lec.get("/studio/questions/new").get_data(as_text=True)
        t.check("the question form has the exam tags", 'name="subject_id"' in form and 'name="paper_id"' in form and "Programming" in form
                and f'data-subject="{subject_id}"' in form and 'data-sections="Section A|Section B"' in form)
        base = {"csrf_token": ltok, "type": "mcq", "points": "1", "opt_label": ["2", "3", "4", "5"], "opt_correct": ["0"]}
        r = lec.post("/studio/questions/new", data=dict(base, body_md=f"own {run}", paper_id=str(paper["id"]), section="Section A"))
        own = db.fetch_all("select id from questions where body_md = :b", {"b": f"own {run}"})[0]["id"]
        row = question(own)
        t.check("own question: approved, the paper's subject filled in", r.status_code == 302 and row["bank_status"] == "approved"
                and row["subject_id"] == subject_id and row["paper_id"] == paper["id"] and row["section"] == "Section A")
        lec.post("/studio/questions/new", data=dict(base, body_md=f"past {run}", paper_id=str(paper["id"]), section="Section A",
                                                    exam_year="2023", source="past_paper"))
        past = db.fetch_all("select id from questions where body_md = :b", {"b": f"past {run}"})[0]["id"]
        t.check("past-paper question waits for an admin", question(past)["bank_status"] == "pending" and question(past)["exam_year"] == 2023)
        r = lec.post("/studio/questions/new", data=dict(base, body_md=f"bad year {run}", exam_year="1800"))
        t.check("a year out of range is refused (400)", r.status_code == 400)
        other_subject = next(x.id for e in tree for l in e.levels for x in l.subjects if e.code == "BAC")
        r = lec.post("/studio/questions/new", data=dict(base, body_md=f"mismatch {run}", subject_id=str(other_subject), paper_id=str(paper["id"])))
        t.check("a paper of another subject is refused (400)", r.status_code == 400 and "another subject" in r.get_data(as_text=True))

        t.section("fits this paper")
        pnode = catalog.paper(paper["id"])
        t.check("fits: 4 options in Section A", fits({"type": "mcq", "options": [1, 2, 3, 4], "section": "Section A"}, pnode) == [])
        problems = fits({"type": "mcq", "options": [1, 2, 3, 4, 5], "section": "Section C"}, pnode)
        t.check("5 options and an unknown section: both explained", len(problems) == 2 and "4 options" in problems[0] and "Section C" in problems[1], problems)
        t.check("an MCQ in the short-answer section is flagged", fits({"type": "mcq", "options": [1, 2, 3, 4], "section": "Section B"}, pnode))
        page = lec.get(f"/studio/questions/{own}").get_data(as_text=True)
        t.check("the edit page shows no problem for a fitting question", "is not a section" not in page and "options; this one has" not in page)
        lec.post(f"/studio/questions/{own}", data=dict(base, csrf_token=token(lec, f"/studio/questions/{own}"), body_md=f"own {run}",
                                                       opt_label=["2", "3", "4", "5", "6"], paper_id=str(paper["id"]), section="Section A"))
        t.check("…and explains it once it has 5 options", "this one has 5" in lec.get(f"/studio/questions/{own}").get_data(as_text=True))

        t.section("the question bank")
        bank = lec.get("/studio/questions").get_data(as_text=True)
        t.check("lists the lecturer's questions with their tags", f"own {run}" in bank and f"past {run}" in bank and "WAITING FOR REVIEW" in bank
                and "Programming" in bank and "2023" in bank)
        t.check("not another lecturer's", f"own {run}" not in other.get("/studio/questions").get_data(as_text=True))
        t.check("filter by source", f"own {run}" not in lec.get("/studio/questions?source=past_paper").get_data(as_text=True)
                and f"past {run}" in lec.get("/studio/questions?source=past_paper").get_data(as_text=True))
        t.check("filter by exam", f"own {run}" in lec.get(f"/studio/questions?exam={exam_id}").get_data(as_text=True)
                and f"own {run}" not in lec.get(f"/studio/questions?exam={hnd.id}").get_data(as_text=True))
        t.check("filter by year and status", f"past {run}" in lec.get("/studio/questions?year=2023&status=pending").get_data(as_text=True)
                and f"past {run}" not in lec.get("/studio/questions?year=2022").get_data(as_text=True))
        t.check("students cannot open the bank (404)", stu.get("/studio/questions").status_code == 404)

        t.section("admins review past-paper questions")
        page = adm.get("/admin/bank").get_data(as_text=True)
        t.check("the review queue shows it with its tags", f"past {run}" in page and "PAST PAPER" in page and "2023" in page)
        t.check("the admin menu links to it with the count", re.search(r'href="/admin/bank"><svg.*?<span>Questions to review</span><span class="count"', adm.get("/admin/").get_data(as_text=True), re.S) is not None)
        btok = token(adm, "/admin/bank")
        adm.post(f"/admin/bank/{past}", data={"csrf_token": btok, "decision": "reject", "comment": ""})
        t.check("sending back needs a comment", question(past)["bank_status"] == "pending")
        adm.post(f"/admin/bank/{past}", data={"csrf_token": btok, "decision": "reject", "comment": "Check option C"})
        t.check("sent back with the comment", (question(past)["bank_status"], question(past)["bank_comment"]) == ("rejected", "Check option C"))
        t.check("the lecturer sees why", "Check option C" in lec.get(f"/studio/questions/{past}").get_data(as_text=True))
        lec.post(f"/studio/questions/{past}", data=dict(base, csrf_token=token(lec, f"/studio/questions/{past}"), body_md=f"past {run} fixed",
                                                        paper_id=str(paper["id"]), section="Section A", exam_year="2023", source="past_paper"))
        t.check("fixed by the lecturer -> waits again", question(past)["bank_status"] == "pending" and question(past)["bank_comment"] is None)
        adm.post(f"/admin/bank/{past}", data={"csrf_token": btok, "decision": "approve"})
        t.check("approved", question(past)["bank_status"] == "approved")
        t.check("lecturers cannot review (404)", lec.post(f"/admin/bank/{past}", data={"csrf_token": ltok, "decision": "approve"}).status_code == 404)
        r = adm.post("/studio/questions/new", data=dict(base, csrf_token=token(adm, "/studio/questions/new"), body_md=f"admin past {run}",
                                                        source="past_paper", subject_id=str(subject_id)))
        t.check("an admin's own past-paper question needs no review",
                db.fetch_all("select bank_status from questions where body_md = :b", {"b": f"admin past {run}"})[0]["bank_status"] == "approved")

        t.section("deleting from the catalogue")
        adm.post(f"/admin/catalogue/subject/{subject_id}", data={"csrf_token": atok, "action": "delete"})
        t.check("subject and its paper gone", not db.fetch_all("select 1 from official_papers where id = :p", {"p": paper["id"]}))
        row = question(own)
        t.check("its questions stay, untagged", row["subject_id"] is None and row["paper_id"] is None)
    finally:
        d = {"d": f"%@{DOMAIN}"}
        db.execute(sa.text("delete from official_exams where code like 'TEST-%'"))
        db.execute(sa.text("delete from questions where author_id in (select id from users where email like :d)"), d)
        db.execute(sa.text("delete from users where email like :d"), d)
    return t.summary()


if __name__ == "__main__":
    sys.exit(main())
