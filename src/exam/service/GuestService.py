"""Guests: people who join an exam with its code, their name and email, and
no account. Their email is checked by a link to the exam that we email them.

    guests = GuestService(db)
    guest = guests.request_link(exam_id, "Amina", "amina@example.com")   # email them a link (src/web/join.py)
    guest = guests.confirm(guest.id, "amina@example.com")                # the link was opened -> verified

The link is signed, not stored; a new one can be sent after RESEND_SECONDS.
A guest gets no exp or rank.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa

from src.base.ServiceErrors import InvalidOperationError, NotFoundError
from src.db.DB import Db
from src.exam.models.ExamGuest import ExamGuest

RESEND_SECONDS = 60


class GuestError(InvalidOperationError):
    """Shown to the guest as it is."""


class GuestNotFoundError(NotFoundError):
    pass


@dataclass(frozen=True)
class GuestRead:
    id: int
    exam_id: int
    email: str
    name: str
    verified: bool
    results_sent_at: datetime | None


def _read(g: ExamGuest) -> GuestRead:
    return GuestRead(g.id, g.exam_id, g.email, g.name, g.verified_at is not None, g.results_sent_at)


class GuestService:
    def __init__(self, db: Db) -> None:
        self._db = db

    def request_link(self, exam_id: int, name: str, email: str) -> GuestRead:
        """The guest (created on first use) to email an exam link to. GuestError if
        a link was sent less than RESEND_SECONDS ago."""
        name, email = (name or "").strip()[:100], (email or "").strip().lower()[:255]
        if not name or "@" not in email:
            raise GuestError("Enter your name and a valid email address.")
        now = datetime.now(UTC)
        with self._db.session() as session:
            g = session.scalars(sa.select(ExamGuest).where(ExamGuest.exam_id == exam_id, ExamGuest.email == email)
                                .with_for_update()).first()
            if g is None:
                g = ExamGuest(exam_id=exam_id, email=email, name=name)
                session.add(g)
            elif g.code_sent_at and now - g.code_sent_at < timedelta(seconds=RESEND_SECONDS):
                raise GuestError("A link was just sent. Check your inbox, or ask again in a minute.")
            g.name, g.code_sent_at = name, now
            session.flush()
            return _read(g)

    def confirm(self, guest_id: int, email: str) -> GuestRead:
        """The guest opened their emailed link: their email is theirs."""
        with self._db.session() as session:
            g = session.get(ExamGuest, guest_id, with_for_update=True)
            if g is None or g.email != (email or "").strip().lower():
                raise GuestError("This link does not work any more. Ask for a new one.")
            if g.verified_at is None:
                g.verified_at = datetime.now(UTC)
            return _read(g)

    def get(self, guest_id: int) -> GuestRead:
        with self._db.session() as session:
            g = session.get(ExamGuest, guest_id)
            if g is None:
                raise GuestNotFoundError(f"Guest {guest_id} does not exist")
            return _read(g)

    def mark_results_sent(self, guest_id: int) -> None:
        with self._db.session() as session:
            g = session.get(ExamGuest, guest_id)
            if g is not None:
                g.results_sent_at = datetime.now(UTC)
