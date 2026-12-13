"""Close-up over HTTPS (#90): while a lecturer has a student's close-up open,
the student's exam page sends a photo every second.

  exam_attempts.focus_until   the close-up is open until then (renewed by the
                              lecturer's page every second or so)

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-13
"""

from __future__ import annotations

from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table exam_attempts add column focus_until timestamptz")


def downgrade() -> None:
    op.execute("alter table exam_attempts drop column focus_until")
