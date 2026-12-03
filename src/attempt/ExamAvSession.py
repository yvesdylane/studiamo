"""ORM model for table `exam_av_sessions` (migration 0026): a lecturer watching
or listening to a student live during an exam (src/attempt/service/LiveService.py)."""

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from src.base.Base import Base, IntPK, NowTS

LIVE_STATUSES = ("requested", "offered", "answered")


class ExamAvSession(Base):
    __tablename__ = "exam_av_sessions"

    id: Mapped[IntPK]
    attempt_id: Mapped[int] = mapped_column(sa.ForeignKey("exam_attempts.id", ondelete="CASCADE"))
    requested_by: Mapped[int | None] = mapped_column(sa.ForeignKey("users.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(sa.String(5))          # video | audio | both
    status: Mapped[str] = mapped_column(sa.String(9), server_default="requested")
    offer: Mapped[str | None] = mapped_column(sa.Text)       # the student's SDP (with its ICE candidates)
    answer: Mapped[str | None] = mapped_column(sa.Text)      # the lecturer's SDP
    note: Mapped[str | None] = mapped_column(sa.String(200))  # why it failed
    created_at: Mapped[NowTS]
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())
