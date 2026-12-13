"""Photo wall (#88): small camera photos sent by the exam page every few seconds.

    photos = ExamPhotoService(db)
    exam_id = photos.check_sender(attempt_id, student_id=7)     # or guest_id=…; errors below
    old = photos.add(attempt_id, exam_id, "abc.jpg")            # file names to delete
    photos.newest(exam_id)        # {attempt_id: PhotoRow} for the wall
    photos.history(attempt_id)    # the kept ones, oldest first
    photos.purge(days=30)         # file names to delete
    photos.focus(attempt_id)      # close-up (#90): a photo every second for FOCUS_SECONDS

Per attempt, one photo every KEEP_EVERY seconds is kept as history; between
two kept ones only the newest is stored (each new one replaces it). Files live
under MEDIA_DIR/photos (src/web/photos.py writes, serves and deletes them).
Who may see the photos is checked by the routes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa

from src.attempt.service.AttemptErrors import AttemptAlreadySubmittedError, AttemptNotFoundError, AttemptNotYoursError
from src.base.ServiceErrors import ConflictError, InvalidOperationError
from src.db.DB import Db

KEEP_EVERY = 120        # seconds between two photos kept as history
MIN_GAP = 8             # seconds: photos sent faster than this are refused
FOCUS_GAP = 0.7         # …during a close-up (one a second)
FOCUS_SECONDS = 6       # a close-up stays open this long after the lecturer's page last asked


class PhotosOffError(InvalidOperationError):
    def __init__(self, exam_id: int) -> None:
        super().__init__(f"Photos are off for exam {exam_id}")


class PhotoTooSoonError(ConflictError):
    def __init__(self, attempt_id: int) -> None:
        super().__init__(f"Attempt {attempt_id} sent a photo less than {MIN_GAP} s ago")


@dataclass(frozen=True)
class PhotoRow:
    id: int
    exam_id: int
    attempt_id: int
    taken_at: datetime
    file_name: str
    kept: bool


def _row(r) -> PhotoRow:
    return PhotoRow(r["id"], r["exam_id"], r["attempt_id"], r["taken_at"], r["file_name"], r["kept"])


class ExamPhotoService:
    def __init__(self, db: Db) -> None:
        self._db = db

    def check_sender(self, attempt_id: int, *, student_id: int | None = None, guest_id: int | None = None) -> int:
        """The exam's id when this person may send a photo for this attempt now."""
        r = self._db.fetch_one(
            "select a.student_id, a.guest_id, a.status, e.id as exam_id, e.photo_wall,"
            " coalesce(a.focus_until > now(), false) as focused,"
            " (select max(taken_at) from exam_photos p where p.attempt_id = a.id) as last"
            " from exam_attempts a join exams e on e.id = a.exam_id where a.id = :a", {"a": attempt_id})
        if r is None:
            raise AttemptNotFoundError(attempt_id)
        mine = r["guest_id"] == guest_id if guest_id is not None else (student_id is not None and r["student_id"] == student_id)
        if not mine:
            raise AttemptNotYoursError(attempt_id)
        if r["status"] != "in_progress":
            raise AttemptAlreadySubmittedError(attempt_id)
        if not (r["photo_wall"] or r["focused"]):
            raise PhotosOffError(r["exam_id"])
        if r["last"] is not None and self._db.scalar(
                "select now() - :t < make_interval(secs => :g)", {"t": r["last"], "g": FOCUS_GAP if r["focused"] else MIN_GAP}):
            raise PhotoTooSoonError(attempt_id)
        return r["exam_id"]

    def add(self, attempt_id: int, exam_id: int, file_name: str) -> list[str]:
        """Store a new photo; returns the files it replaced (to delete)."""
        with self._db.transaction() as conn:
            conn.execute(sa.text("select id from exam_attempts where id = :a for update"), {"a": attempt_id})
            keep = not conn.execute(sa.text(
                "select 1 from exam_photos where attempt_id = :a and kept and taken_at > now() - make_interval(secs => :k)"),
                {"a": attempt_id, "k": KEEP_EVERY}).first()
            old = [r[0] for r in conn.execute(sa.text(
                "delete from exam_photos where attempt_id = :a and not kept returning file_name"), {"a": attempt_id})]
            conn.execute(sa.text("insert into exam_photos (exam_id, attempt_id, file_name, kept) values (:e, :a, :f, :k)"),
                         {"e": exam_id, "a": attempt_id, "f": file_name, "k": keep})
        return old

    def focus(self, attempt_id: int) -> PhotoRow | None:
        """Open (or keep open) the close-up of an attempt in progress; returns its newest photo."""
        self._db.execute("update exam_attempts set focus_until = now() + make_interval(secs => :s)"
                         " where id = :a and status = 'in_progress'", {"s": FOCUS_SECONDS, "a": attempt_id})
        r = self._db.fetch_one("select * from exam_photos where attempt_id = :a order by taken_at desc limit 1", {"a": attempt_id})
        return _row(r) if r else None

    def unfocus(self, attempt_id: int) -> None:
        self._db.execute("update exam_attempts set focus_until = null where id = :a", {"a": attempt_id})

    def newest(self, exam_id: int) -> dict[int, PhotoRow]:
        rows = self._db.fetch_all(
            "select distinct on (attempt_id) * from exam_photos where exam_id = :e order by attempt_id, taken_at desc",
            {"e": exam_id})
        return {r["attempt_id"]: _row(r) for r in rows}

    def history(self, attempt_id: int) -> list[PhotoRow]:
        return [_row(r) for r in self._db.fetch_all(
            "select * from exam_photos where attempt_id = :a order by taken_at", {"a": attempt_id})]

    def counts(self, exam_id: int) -> dict[int, int]:
        """{attempt_id: photos stored}, for the results page."""
        return {r["attempt_id"]: r["n"] for r in self._db.fetch_all(
            "select attempt_id, count(*) as n from exam_photos where exam_id = :e group by attempt_id", {"e": exam_id})}

    def get(self, photo_id: int) -> PhotoRow | None:
        r = self._db.fetch_one("select * from exam_photos where id = :p", {"p": photo_id})
        return _row(r) if r else None

    def set_keep(self, attempt_id: int, keep: bool) -> None:
        self._db.execute("update exam_attempts set keep_photos = :k where id = :a", {"k": keep, "a": attempt_id})

    def kept(self, attempt_id: int) -> bool:
        return bool(self._db.scalar("select keep_photos from exam_attempts where id = :a", {"a": attempt_id}))

    def purge(self, days: int) -> list[str]:
        """Delete photos of attempts that ended (or started, if never submitted)
        more than `days` days ago, except attempts kept for review."""
        rows = self._db.fetch_all(
            "delete from exam_photos p using exam_attempts a where a.id = p.attempt_id and not a.keep_photos"
            " and coalesce(a.submitted_at, a.started_at) < now() - make_interval(days => :d) returning p.file_name",
            {"d": days})
        return [r["file_name"] for r in rows]

    def known(self, names: list[str]) -> set[str]:
        """Which of these file names still have a row (the rest are leftovers)."""
        if not names:
            return set()
        return {r["file_name"] for r in self._db.fetch_all(
            "select file_name from exam_photos where file_name = any(:n)", {"n": names})}
