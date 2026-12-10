"""Every exam and every note on Studiamo, for the admin's Exams and Notes
pages: search, filters, pages. Read only; editing goes through the studio."""

from __future__ import annotations

from datetime import UTC, datetime

from src.base.Paging import clamp
from src.db.DB import Db

EXAM_STATES = ("upcoming", "running", "closed", "always")   # 'always' = practice exams without times
REVIEW_STATES = ("draft", "pending", "approved", "rejected")


class AdminListService:
    def __init__(self, db: Db) -> None:
        self._db = db

    # ---------------------------------------------------------------- exams
    def _exam_where(self, search: str, state: str | None, kind: str | None, published: str | None) -> tuple[str, dict]:
        where, params = ["true"], {"now": datetime.now(UTC)}
        if search:
            where.append("(lower(x.title) like :q or lower(coalesce(c.code, '')) like :q or lower(coalesce(c.title, '')) like :q"
                         " or lower(coalesce(u.name, '')) like :q or lower(coalesce(u.email, '')) like :q or upper(coalesce(x.join_code, '')) = upper(:code))")
            params["q"] = "%" + search.strip().lower().replace("%", r"\%").replace("_", r"\_") + "%"
            params["code"] = search.strip()
        if kind in ("scheduled", "system"):
            where.append("x.kind::text = :kind")
            params["kind"] = kind
        if published == "yes":
            where.append("x.published")
        elif published == "no":
            where.append("not x.published")
        if state == "upcoming":
            where.append("x.opens_at > :now")
        elif state == "running":
            where.append("x.opens_at <= :now and x.closes_at > :now")
        elif state == "closed":
            where.append("x.closes_at <= :now")
        elif state == "always":
            where.append("x.opens_at is null")
        return " and ".join(where), params

    _EXAM_FROM = """ from exams x left join courses c on c.id = x.course_id left join users u on u.id = x.created_by """

    def exams(self, *, search: str = "", state: str | None = None, kind: str | None = None, published: str | None = None,
              limit: int = 25, offset: int = 0) -> list[dict]:
        limit, offset = clamp(limit, offset)
        where, params = self._exam_where(search, state, kind, published)
        rows = self._db.fetch_all(f"""
            select x.id, x.title, x.kind::text as kind, x.published, x.review_status, x.opens_at, x.closes_at,
                   x.duration_minutes, x.max_attempts, x.questions_per_attempt, x.max_exp, x.exp_set_at, x.proposed_exp,
                   x.join_code, x.join_enabled, x.course_id, c.code as course_code, c.title as course_title,
                   u.name as author, u.email as author_email,
                   (select count(*) from exam_questions q where q.exam_id = x.id) as pool,
                   (select count(*) from exam_attempts a where a.exam_id = x.id) as attempts,
                   (select count(*) from exam_attempts a where a.exam_id = x.id and a.status = 'in_progress') as writing
            {self._EXAM_FROM} where {where}
            order by case when x.opens_at <= :now and x.closes_at > :now then 0 when x.opens_at > :now then 1
                          when x.closes_at <= :now then 2 else 3 end,      -- running, upcoming, closed, practice
                     case when x.opens_at > :now then x.opens_at end,      -- upcoming: soonest first
                     x.opens_at desc nulls last, x.id desc
            limit :limit offset :offset""", {**params, "limit": limit, "offset": offset})
        now = params["now"]
        for r in rows:
            r["state"] = ("always" if r["opens_at"] is None else "upcoming" if r["opens_at"] > now
                          else "running" if r["closes_at"] and r["closes_at"] > now else "closed")
        return rows

    def count_exams(self, **filters) -> int:
        where, params = self._exam_where(filters.get("search", ""), filters.get("state"), filters.get("kind"), filters.get("published"))
        return int(self._db.scalar(f"select count(*) {self._EXAM_FROM} where {where}", params) or 0)

    # ---------------------------------------------------------------- notes
    _NOTE_FROM = """ from topic_notes n join course_topics t on t.id = n.topic_id join courses c on c.id = t.course_id
                     left join users u on u.id = c.created_by """

    def _note_where(self, search: str, status: str | None, course_id: int | None) -> tuple[str, dict]:
        where, params = ["true"], {}
        if search:
            where.append("(lower(n.title) like :q or lower(t.title) like :q or lower(c.code) like :q or lower(c.title) like :q"
                         " or lower(coalesce(u.name, '')) like :q)")
            params["q"] = "%" + search.strip().lower().replace("%", r"\%").replace("_", r"\_") + "%"
        if status in REVIEW_STATES:
            where.append("n.review_status = :status")
            params["status"] = status
        if course_id is not None:
            where.append("c.id = :course")
            params["course"] = course_id
        return " and ".join(where), params

    def notes(self, *, search: str = "", status: str | None = None, course_id: int | None = None,
              limit: int = 25, offset: int = 0) -> list[dict]:
        limit, offset = clamp(limit, offset)
        where, params = self._note_where(search, status, course_id)
        return self._db.fetch_all(f"""
            select n.id, n.title, n.published, n.review_status, n.max_exp, n.proposed_exp, n.reading_seconds, n.created_at,
                   t.id as topic_id, t.title as topic_title, c.id as course_id, c.code as course_code, c.title as course_title,
                   u.name as author,
                   (select count(*) from student_completed_notes p where p.note_id = n.id) as readers
            {self._NOTE_FROM} where {where}
            order by c.code, t.position, n.position, n.id
            limit :limit offset :offset""", {**params, "limit": limit, "offset": offset})

    def count_notes(self, **filters) -> int:
        where, params = self._note_where(filters.get("search", ""), filters.get("status"), filters.get("course_id"))
        return int(self._db.scalar(f"select count(*) {self._NOTE_FROM} where {where}", params) or 0)

    def courses(self) -> list[dict]:
        return self._db.fetch_all("select id, code, title from courses order by code")

    def topics(self) -> list[dict]:
        """Every topic, with its course, for moving a note."""
        return self._db.fetch_all("""select t.id, t.title, c.id as course_id, c.code as course_code, c.title as course_title
                                       from course_topics t join courses c on c.id = t.course_id order by c.code, t.position, t.id""")
