"""Each attempt keeps the questions as the student got them (#80).

  exam_attempt_questions.snapshot   jsonb: text, type, options and right
                    answers, points, model answers, keywords, test cases.
                    Null for attempts started before this change: they keep
                    reading the live question.

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-12
"""

from __future__ import annotations

from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table exam_attempt_questions add column snapshot jsonb")


def downgrade() -> None:
    op.execute("alter table exam_attempt_questions drop column snapshot")
