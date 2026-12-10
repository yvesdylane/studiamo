"""Lecturers propose the exp; only admins set it.

exams, exercises and topic_notes get proposed_exp: what the lecturer thinks
it should give. Admins see it, prefilled, where they set max_exp. A proposal
never gives anyone exp by itself.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-10
"""

from __future__ import annotations

from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
alter table exams add column proposed_exp integer check (proposed_exp between 0 and 100000);
alter table exercises add column proposed_exp integer check (proposed_exp between 0 and 100000);
alter table topic_notes add column proposed_exp integer check (proposed_exp between 0 and 100000);
""")


def downgrade() -> None:
    op.execute("""
alter table exams drop column proposed_exp;
alter table exercises drop column proposed_exp;
alter table topic_notes drop column proposed_exp;
""")
