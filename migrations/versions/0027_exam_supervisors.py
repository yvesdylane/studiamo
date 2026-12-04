"""Exam supervisors: people a lecturer adds to help watch an exam.

  exam_supervisors
      a supervisor sees the exam's results page live, can watch or listen to a
      student (camera/microphone), end a student's attempt, and use the entry
      waiting room. They cannot edit the exam, grade, export or email results.

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-04
"""

from __future__ import annotations

from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
create table exam_supervisors (
  exam_id integer not null references exams(id) on delete cascade,
  user_id integer not null references users(id) on delete cascade,
  added_by integer references users(id) on delete set null,
  created_at timestamptz not null default now(),
  primary key (exam_id, user_id)
);
create index exam_supervisors_user_idx on exam_supervisors (user_id);
""")


def downgrade() -> None:
    op.execute("drop table exam_supervisors")
