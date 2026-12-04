"""Live watching of an exam attempt: the lecturer sees and/or hears the student.

The picture and sound go straight from the student's browser to the
lecturer's (WebRTC); the server only passes the two connection descriptions
along, through one exam_av_sessions row:

    lecturer  request(kind)    -> status 'requested'
    student   offer(sdp)       -> 'offered'    (the exam page turns the camera/mic on)
    lecturer  answer(sdp)      -> 'answered'   (the picture starts)
    either    stop() / fail()  -> 'stopped' / 'failed' (the camera/mic go off)

One live session per attempt at a time; submitting the attempt stops it.
Whether the lecturer may see the exam is checked by the route.
"""

from __future__ import annotations

import sqlalchemy as sa

from src.attempt.AttemptStatus import AttemptStatus
from src.attempt.ExamAttempt import ExamAttempt
from src.attempt.ExamAvSession import LIVE_STATUSES, ExamAvSession
from src.attempt.service.AttemptErrors import AttemptAlreadySubmittedError, AttemptNotFoundError, AttemptNotYoursError
from src.base.ServiceErrors import ConflictError, InvalidOperationError, NotFoundError
from src.db.DB import Db

KINDS = ("video", "audio", "both")
MAX_SDP = 20_000


class LiveSessionNotFoundError(NotFoundError):
    def __init__(self, session_id: int) -> None:
        super().__init__(f"Live session {session_id} does not exist")


class LiveSessionStateError(ConflictError):
    def __init__(self, session_id: int, status: str) -> None:
        super().__init__(f"Live session {session_id} is {status}")


class ExamLiveService:
    def __init__(self, db: Db) -> None:
        self._db = db

    # ------------------------------------------------------------ lecturer
    def request(self, exam_id: int, attempt_id: int, requested_by: int | None, kind: str) -> dict:
        """Ask the student's exam page to send its camera and/or microphone.
        Replaces any live session the attempt already has."""
        if kind not in KINDS:
            raise InvalidOperationError(f"unknown kind {kind!r}")
        with self._db.session() as session:
            attempt = session.get(ExamAttempt, attempt_id, with_for_update=True)
            if attempt is None or attempt.exam_id != exam_id:
                raise AttemptNotFoundError("exam", attempt_id)
            if attempt.status != AttemptStatus.IN_PROGRESS:
                raise AttemptAlreadySubmittedError(attempt_id)
            self._stop_live(session, attempt_id)
            row = ExamAvSession(attempt_id=attempt_id, requested_by=requested_by, kind=kind, status="requested")
            session.add(row)
            session.flush()
            return self._read(row)

    def get(self, exam_id: int, session_id: int) -> dict:
        with self._db.session() as session:
            return self._read(self._for_exam(session, exam_id, session_id), offer=True)

    def answer(self, exam_id: int, session_id: int, sdp: str) -> dict:
        with self._db.session() as session:
            row = self._for_exam(session, exam_id, session_id, lock=True)
            if row.status != "offered":
                raise LiveSessionStateError(session_id, row.status)
            row.answer, row.status, row.updated_at = _sdp(sdp), "answered", sa.func.now()
            session.flush()
            return self._read(row)

    def stop(self, exam_id: int, session_id: int) -> None:
        with self._db.session() as session:
            row = self._for_exam(session, exam_id, session_id, lock=True)
            if row.status in LIVE_STATUSES:
                row.status, row.updated_at = "stopped", sa.func.now()

    # ------------------------------------------------------------- student
    def offer(self, attempt_id: int, session_id: int, student_id: int | None, sdp: str, *,
              guest_id: int | None = None) -> None:
        with self._db.session() as session:
            row = self._for_owner(session, attempt_id, session_id, student_id, guest_id)
            if row.status != "requested":
                raise LiveSessionStateError(session_id, row.status)
            row.offer, row.status, row.updated_at = _sdp(sdp), "offered", sa.func.now()

    def fail(self, attempt_id: int, session_id: int, student_id: int | None, note: str, *,
             guest_id: int | None = None) -> None:
        """The exam page could not turn the camera/mic on (refused, no device…)."""
        with self._db.session() as session:
            row = self._for_owner(session, attempt_id, session_id, student_id, guest_id)
            if row.status in LIVE_STATUSES:
                row.status, row.note, row.updated_at = "failed", (note or "")[:200], sa.func.now()

    # ------------------------------------------------------------- helpers
    @staticmethod
    def _stop_live(session, attempt_id: int) -> None:
        session.execute(sa.update(ExamAvSession).where(
            ExamAvSession.attempt_id == attempt_id, ExamAvSession.status.in_(LIVE_STATUSES)
        ).values(status="stopped", updated_at=sa.func.now()))

    @staticmethod
    def _for_exam(session, exam_id: int, session_id: int, *, lock: bool = False) -> ExamAvSession:
        row = session.get(ExamAvSession, session_id, with_for_update=lock)
        attempt = row and session.get(ExamAttempt, row.attempt_id)
        if row is None or attempt is None or attempt.exam_id != exam_id:
            raise LiveSessionNotFoundError(session_id)
        return row

    @staticmethod
    def _for_owner(session, attempt_id: int, session_id: int, student_id: int | None, guest_id: int | None) -> ExamAvSession:
        attempt = session.get(ExamAttempt, attempt_id)
        if attempt is None:
            raise AttemptNotFoundError("exam", attempt_id)
        mine = attempt.guest_id == guest_id if guest_id is not None else (
            student_id is not None and attempt.student_id == student_id)
        if not mine:
            raise AttemptNotYoursError(attempt_id)
        row = session.get(ExamAvSession, session_id, with_for_update=True)
        if row is None or row.attempt_id != attempt_id:
            raise LiveSessionNotFoundError(session_id)
        return row

    @staticmethod
    def _read(row: ExamAvSession, *, offer: bool = False) -> dict:
        data = {"id": row.id, "attempt_id": row.attempt_id, "kind": row.kind, "status": row.status, "note": row.note}
        if offer:
            data["offer"] = row.offer if row.status == "offered" else None
        return data


def _sdp(text: str) -> str:
    text = text or ""        # kept exactly: a description ends with a line break
    if not text.lstrip().startswith("v=0") or len(text) > MAX_SDP:
        raise InvalidOperationError("not a session description")
    return text
