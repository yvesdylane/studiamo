"""Exam supervisors (table exam_supervisors): people a lecturer adds to help
watch one exam. Who may manage them, and what a supervisor may open, is
decided in the routes (studio_tests._supervised_exam)."""

from __future__ import annotations

import sqlalchemy as sa

from src.base.ServiceErrors import ConflictError, NotFoundError
from src.db.DB import Db


class SupervisorAccountNotFoundError(NotFoundError):
    def __init__(self, email: str) -> None:
        super().__init__(f"No Studiamo account uses {email}")
        self.email = email


class SupervisorIsOwnerError(ConflictError):
    def __init__(self) -> None:
        super().__init__("That is the exam's own lecturer")


class SupervisorService:
    def __init__(self, db: Db) -> None:
        self._db = db

    def list(self, exam_id: int) -> list[dict]:
        with self._db.session() as s:
            return [dict(r) for r in s.execute(sa.text(
                "select u.id, u.name, u.email, es.created_at from exam_supervisors es join users u on u.id = es.user_id"
                " where es.exam_id = :e order by u.name"), {"e": exam_id}).mappings()]

    def add(self, exam_id: int, email: str, added_by: int | None) -> dict:
        """Add the account using this email. Returns {"id", "name", "email", "new"}."""
        email = (email or "").strip().lower()
        with self._db.session() as s:
            user = s.execute(sa.text("select id, name, email from users where lower(email) = :m"), {"m": email}).mappings().first()
            if user is None:
                raise SupervisorAccountNotFoundError(email)
            owner = s.execute(sa.text("select created_by from exams where id = :e"), {"e": exam_id}).scalar()
            if owner == user["id"]:
                raise SupervisorIsOwnerError()
            new = s.execute(sa.text(
                "insert into exam_supervisors (exam_id, user_id, added_by) values (:e, :u, :by)"
                " on conflict do nothing returning user_id"), {"e": exam_id, "u": user["id"], "by": added_by}).scalar() is not None
            return {**dict(user), "new": new}

    def remove(self, exam_id: int, user_id: int) -> None:
        with self._db.session() as s:
            s.execute(sa.text("delete from exam_supervisors where exam_id = :e and user_id = :u"), {"e": exam_id, "u": user_id})

    def supervises(self, exam_id: int, user_id: int) -> bool:
        with self._db.session() as s:
            return s.execute(sa.text("select 1 from exam_supervisors where exam_id = :e and user_id = :u"),
                             {"e": exam_id, "u": user_id}).first() is not None

    def exams_of(self, user_id: int) -> list[dict]:
        """The exams this person supervises, soonest/most recent first."""
        with self._db.session() as s:
            return [dict(r) for r in s.execute(sa.text(
                "select e.id, e.title, e.opens_at, e.closes_at, e.duration_minutes, c.code as course_code, u.name as lecturer"
                " from exam_supervisors es join exams e on e.id = es.exam_id left join courses c on c.id = e.course_id"
                " left join users u on u.id = e.created_by where es.user_id = :u"
                " order by (e.closes_at is null or e.closes_at > now()) desc, e.opens_at desc nulls last"), {"u": user_id}).mappings()]
