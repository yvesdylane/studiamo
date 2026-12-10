"""Reopening a finished exam for chosen people.

  exam_extensions   per person (by email: a student or a guest), extra
                    attempts and a later closing time for one exam
  exam_attempts.closes_at   the closing time an attempt started under, when
                    later than the exam's (an extension): its deadline uses it

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-10
"""

from __future__ import annotations

from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
create table exam_extensions (
  id serial primary key,
  exam_id integer not null references exams(id) on delete cascade,
  email varchar(320) not null,
  extra_attempts integer not null default 1 check (extra_attempts between 0 and 10),
  closes_at timestamptz not null,
  created_by integer references users(id) on delete set null,
  created_at timestamptz not null default now(),
  unique (exam_id, email)
);
alter table exam_attempts add column closes_at timestamptz;
""")


def downgrade() -> None:
    op.execute("""
drop table exam_extensions;
alter table exam_attempts drop column closes_at;
""")
