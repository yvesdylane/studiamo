"""Photo wall (#88): during an exam with photos on, each student's exam page
sends a small camera photo every few seconds; the exam's lecturers,
supervisors and admins see the newest of each on one page.

  exams.photo_wall           the lecturer switched photos on for this exam
  exam_attempts.keep_photos  kept past the retention period (attempt under review)
  exam_photos                one row per photo kept; the file is MEDIA_DIR/photos/<file_name>.
                             Between two kept photos (one every 2 minutes) only
                             the newest is stored.

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-13
"""

from __future__ import annotations

from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table exams add column photo_wall boolean not null default false")
    op.execute("alter table exam_attempts add column keep_photos boolean not null default false")
    op.execute("""
        create table exam_photos (
            id bigserial primary key,
            exam_id integer not null references exams(id) on delete cascade,
            attempt_id integer not null references exam_attempts(id) on delete cascade,
            taken_at timestamptz not null default now(),
            file_name varchar(64) not null unique,
            kept boolean not null default false
        )""")
    op.execute("create index exam_photos_attempt on exam_photos (attempt_id, taken_at desc)")
    op.execute("create index exam_photos_exam on exam_photos (exam_id)")


def downgrade() -> None:
    op.execute("drop table exam_photos")
    op.execute("alter table exam_attempts drop column keep_photos")
    op.execute("alter table exams drop column photo_wall")
