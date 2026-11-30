"""an emailed exam link for guests, and the lecturer's entry check

  exams.entry_check     the lecturer checks each person before they may start:
                        they test their camera and microphone and film their
                        room; the lecturer watches it and lets them in or not
  exam_entry_checks     one per person and exam (a student OR a guest):
                        status 'pending' | 'approved' | 'refused', the room
                        video (a file in MEDIA_DIR/checks), what the camera and
                        microphone test found, and the lecturer's note
  exam_guests           guests now confirm their email by opening a link
                        (code_sent_at is when the last link was sent); the
                        6-digit code columns are no longer used

Revision ID: 0022
Revises: 0021
Create Date: 2026-11-30
"""

from __future__ import annotations

from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        alter table exams add column entry_check boolean not null default false;

        create table exam_entry_checks (
            id            serial primary key,
            exam_id       integer not null references exams(id) on delete cascade,
            student_id    integer references users(id) on delete cascade,
            guest_id      integer references exam_guests(id) on delete cascade,
            status        varchar(10) not null default 'pending' check (status in ('pending', 'approved', 'refused')),
            video_name    varchar(80),
            camera_ok     boolean not null default false,
            mic_ok        boolean not null default false,
            note          text,
            submitted_at  timestamptz not null default now(),
            decided_at    timestamptz,
            decided_by    integer references users(id) on delete set null,
            constraint exam_entry_checks_one_owner check ((student_id is null) <> (guest_id is null)),
            unique (exam_id, student_id),
            unique (exam_id, guest_id)
        );
        create index exam_entry_checks_exam_idx on exam_entry_checks (exam_id, status);
        """
    )


def downgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        drop table if exists exam_entry_checks;
        alter table exams drop column if exists entry_check;
        """
    )
