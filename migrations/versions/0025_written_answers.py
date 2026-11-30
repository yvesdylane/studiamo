"""written answers marked automatically: model answers and key words, and essays

  questions.type     may also be 'essay': a long typed answer, marked on its key
                     points and always confirmed by a lecturer
  questions          model_answers (jsonb [text]) and keywords (jsonb [{label,
                     words, weight, important}]) for short answers and essays;
                     both empty: marked by hand, as before

Revision ID: 0025
Revises: 0024
Create Date: 2026-11-30
"""

from __future__ import annotations

from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        alter type question_type add value if not exists 'essay';
        alter table questions add column model_answers jsonb not null default '[]';
        alter table questions add column keywords jsonb not null default '[]';
        """
    )


def downgrade() -> None:
    # postgres cannot drop an enum value: essays become short answers
    op.get_bind().exec_driver_sql(
        """
        update questions set type = 'short_answer' where type::text = 'essay';
        alter table questions drop column if exists keywords;
        alter table questions drop column if exists model_answers;
        """
    )
