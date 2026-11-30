"""ORM models for the catalogue of official exams (migration 0024):
official_exams > official_levels > official_subjects > official_papers."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.base.Base import Base, IntPK, NowTS


class OfficialExam(Base):
    __tablename__ = "official_exams"

    id: Mapped[IntPK]
    code: Mapped[str] = mapped_column(sa.String(20), unique=True)      # GCE-OL, HND, BAC
    name: Mapped[str] = mapped_column(sa.String(120))
    language: Mapped[str] = mapped_column(sa.String(4), server_default="en")   # en | fr | both
    grading: Mapped[dict] = mapped_column(JSONB, server_default="{}")         # used by mock papers
    sort: Mapped[int] = mapped_column(sa.SmallInteger, server_default="0")
    created_at: Mapped[NowTS]


class OfficialLevel(Base):
    __tablename__ = "official_levels"

    id: Mapped[IntPK]
    exam_id: Mapped[int] = mapped_column(sa.ForeignKey("official_exams.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(sa.String(120))       # Software Engineering, Série C
    sort: Mapped[int] = mapped_column(sa.SmallInteger, server_default="0")


class OfficialSubject(Base):
    __tablename__ = "official_subjects"

    id: Mapped[IntPK]
    level_id: Mapped[int] = mapped_column(sa.ForeignKey("official_levels.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(sa.String(120))
    sort: Mapped[int] = mapped_column(sa.SmallInteger, server_default="0")


class OfficialPaper(Base):
    __tablename__ = "official_papers"

    id: Mapped[IntPK]
    subject_id: Mapped[int] = mapped_column(sa.ForeignKey("official_subjects.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(sa.String(80))        # Paper 1
    duration_minutes: Mapped[int | None]
    question_count: Mapped[int | None]
    mcq_options: Mapped[int | None] = mapped_column(sa.SmallInteger)   # options per MCQ, when the paper fixes it
    sections: Mapped[list] = mapped_column(JSONB, server_default="[]")  # [{name, type, questions}]
    instructions: Mapped[str | None] = mapped_column(sa.Text)
    sort: Mapped[int] = mapped_column(sa.SmallInteger, server_default="0")
