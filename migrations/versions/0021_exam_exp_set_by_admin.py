"""only admins set an exam's exp: exams.exp_set_at

  exams.exp_set_at   when an admin set max_exp; null = not set yet. Until then
                     the exam gives no exp or Xexp; when an admin sets it, every
                     student who already took the exam gets what their best
                     score earns (ProgressService.set_exam_exp).

Exams that exist already keep the exp they give, so they count as set.

Revision ID: 0021
Revises: 0020
Create Date: 2026-11-29
"""

from __future__ import annotations

from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        alter table exams add column exp_set_at timestamptz;
        update exams set exp_set_at = coalesce(reviewed_at, now());
        """
    )


def downgrade() -> None:
    op.get_bind().exec_driver_sql("alter table exams drop column if exists exp_set_at;")
