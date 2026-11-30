"""Entry check: before an exam with entry_check, each person tests their camera
and microphone and films their room; the lecturer watches the video and lets
them in, or refuses with a reason (they may then try again).

    checks = EntryCheckService(db)
    checks.submit(exam_id, video_name, camera_ok=True, mic_ok=True, student_id=7)   # or guest_id=…
    checks.get_for(exam_id, student_id=7)          # -> CheckRead | None, its status
    checks.list_for_exam(exam_id)                  # the lecturer's waiting room
    checks.decide(check_id, exam_id, approve=False, by=lecturer_id, note="Show your desk")
    checks.is_approved(exam_id, student_id=7)

The video is a file under MEDIA_DIR/checks (src/web/entry_check.py stores it);
this service only keeps its name.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

import sqlalchemy as sa

from src.base.ServiceErrors import InvalidOperationError, NotFoundError
from src.db.DB import Db
from src.exam.models.ExamGuest import ExamEntryCheck, ExamGuest
from src.user.models.User import User


class EntryCheckError(InvalidOperationError):
    """Shown to the person as it is."""


class EntryCheckNotFoundError(NotFoundError):
    pass


@dataclass(frozen=True)
class CheckRead:
    id: int
    exam_id: int
    student_id: int | None
    guest_id: int | None
    name: str
    email: str
    status: str            # pending | approved | refused
    video_name: str | None
    camera_ok: bool
    mic_ok: bool
    note: str | None
    submitted_at: datetime
    decided_at: datetime | None


def _owner(student_id: int | None, guest_id: int | None):
    if (student_id is None) == (guest_id is None):
        raise ValueError("give a student_id or a guest_id")
    return ExamEntryCheck.student_id == student_id if student_id is not None else ExamEntryCheck.guest_id == guest_id


class EntryCheckService:
    def __init__(self, db: Db) -> None:
        self._db = db

    def _query(self):
        return (sa.select(ExamEntryCheck, sa.func.coalesce(User.name, ExamGuest.name), sa.func.coalesce(User.email, ExamGuest.email))
                .outerjoin(User, User.id == ExamEntryCheck.student_id)
                .outerjoin(ExamGuest, ExamGuest.id == ExamEntryCheck.guest_id))

    @staticmethod
    def _read(row) -> CheckRead:
        c, name, email = row
        return CheckRead(c.id, c.exam_id, c.student_id, c.guest_id, name, email, c.status, c.video_name,
                         c.camera_ok, c.mic_ok, c.note, c.submitted_at, c.decided_at)

    def submit(self, exam_id: int, video_name: str, *, camera_ok: bool, mic_ok: bool,
               student_id: int | None = None, guest_id: int | None = None) -> tuple[CheckRead, str | None]:
        """Send (or send again after a refusal) a check. Returns it and the name of
        the video it replaces, for the caller to delete. EntryCheckError once approved."""
        where = _owner(student_id, guest_id)
        with self._db.session() as session:
            c = session.scalars(sa.select(ExamEntryCheck).where(ExamEntryCheck.exam_id == exam_id, where)
                                .with_for_update()).first()
            old = None
            if c is None:
                c = ExamEntryCheck(exam_id=exam_id, student_id=student_id, guest_id=guest_id)
                session.add(c)
            elif c.status == "approved":
                raise EntryCheckError("Your lecturer already let you in.")
            else:
                old = c.video_name
            c.status, c.video_name, c.camera_ok, c.mic_ok = "pending", video_name, camera_ok, mic_ok
            c.note, c.decided_at, c.decided_by, c.submitted_at = None, None, None, datetime.now(UTC)
            session.flush()
            check_id = c.id
        return self.get(check_id), old

    def get(self, check_id: int) -> CheckRead:
        with self._db.session() as session:
            row = session.execute(self._query().where(ExamEntryCheck.id == check_id)).first()
            if row is None:
                raise EntryCheckNotFoundError(f"Entry check {check_id} does not exist")
            return self._read(row)

    def get_for(self, exam_id: int, *, student_id: int | None = None, guest_id: int | None = None) -> CheckRead | None:
        with self._db.session() as session:
            row = session.execute(self._query().where(ExamEntryCheck.exam_id == exam_id,
                                                      _owner(student_id, guest_id))).first()
            return self._read(row) if row else None

    def is_approved(self, exam_id: int, *, student_id: int | None = None, guest_id: int | None = None) -> bool:
        check = self.get_for(exam_id, student_id=student_id, guest_id=guest_id)
        return check is not None and check.status == "approved"

    def list_for_exam(self, exam_id: int) -> list[CheckRead]:
        """Waiting first (oldest first), then the decided ones (latest first)."""
        with self._db.session() as session:
            rows = session.execute(self._query().where(ExamEntryCheck.exam_id == exam_id)).all()
        checks = [self._read(r) for r in rows]
        waiting = sorted((c for c in checks if c.status == "pending"), key=lambda c: c.submitted_at)
        decided = sorted((c for c in checks if c.status != "pending"), key=lambda c: c.decided_at or c.submitted_at, reverse=True)
        return waiting + decided

    def count_waiting(self, exam_ids: list[int]) -> dict[int, int]:
        if not exam_ids:
            return {}
        with self._db.session() as session:
            rows = session.execute(sa.select(ExamEntryCheck.exam_id, sa.func.count())
                                   .where(ExamEntryCheck.exam_id.in_(exam_ids), ExamEntryCheck.status == "pending")
                                   .group_by(ExamEntryCheck.exam_id)).all()
        return {exam_id: n for exam_id, n in rows}

    def decide(self, check_id: int, exam_id: int, *, approve: bool, by: int, note: str = "") -> CheckRead:
        note = (note or "").strip()[:500]
        if not approve and not note:
            raise EntryCheckError("Say why, so they know what to fix.")
        with self._db.session() as session:
            c = session.get(ExamEntryCheck, check_id, with_for_update=True)
            if c is None or c.exam_id != exam_id:
                raise EntryCheckNotFoundError(f"Entry check {check_id} does not exist")
            c.status, c.note = ("approved" if approve else "refused"), (note or None)
            c.decided_at, c.decided_by = datetime.now(UTC), by
        return self.get(check_id)
