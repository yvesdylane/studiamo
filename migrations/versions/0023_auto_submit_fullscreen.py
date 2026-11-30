"""exam_attempts.auto_submitted may also be 'fullscreen': the student left full
screen, which now submits the exam at once (src/static/js/exam-guard.js)

Revision ID: 0023
Revises: 0022
Create Date: 2026-11-30
"""

from __future__ import annotations

from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        alter table exam_attempts drop constraint if exists exam_attempts_auto_submitted_check;
        alter table exam_attempts add constraint exam_attempts_auto_submitted_check
            check (auto_submitted in ('left', 'back', 'fullscreen'));
        """
    )


def downgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        update exam_attempts set auto_submitted = 'left' where auto_submitted = 'fullscreen';
        alter table exam_attempts drop constraint if exists exam_attempts_auto_submitted_check;
        alter table exam_attempts add constraint exam_attempts_auto_submitted_check
            check (auto_submitted in ('left', 'back'));
        """
    )
