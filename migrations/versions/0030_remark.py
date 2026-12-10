"""Re-marking exam attempts after a correction.

  exam_attempts.answers        the answers as submitted (null: older attempts,
                               read back from their record when re-marked)
  exam_attempts.manual_points  points a lecturer gave by hand, by question id:
                               kept when the attempt is marked again
  exam_attempts.remarked_at, exams.remarked_at   when it was last re-marked

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-10
"""

from __future__ import annotations

from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
alter table exam_attempts add column answers jsonb, add column manual_points jsonb not null default '{}',
                          add column remarked_at timestamptz;
alter table exams add column remarked_at timestamptz;
""")


def downgrade() -> None:
    op.execute("""
alter table exam_attempts drop column answers, drop column manual_points, drop column remarked_at;
alter table exams drop column remarked_at;
""")
