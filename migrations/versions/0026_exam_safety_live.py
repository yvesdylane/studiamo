"""Exam safety and live watching.

  exam_attempts.draft_answers / draft_saved_at
      the exam page saves the answers every few seconds (src/static/js/exam-live.js);
      a late submission, an abandoned attempt and a lecturer's "Submit for them"
      are graded on what was saved before the deadline, never on nothing.
  exam_attempts.auto_submitted may also be 'lecturer' (submitted by the lecturer).
  exam_av_sessions
      a lecturer watching or listening to a student live (WebRTC). The two
      browsers exchange their offer and answer through this row.
  rate_limits
      hits per key per time window (src/web/ratelimit.py).

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-03
"""

from __future__ import annotations

from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        alter table exam_attempts
            add column draft_answers jsonb not null default '[]',
            add column draft_saved_at timestamptz;
        alter table exam_attempts drop constraint if exists exam_attempts_auto_submitted_check;
        alter table exam_attempts add constraint exam_attempts_auto_submitted_check
            check (auto_submitted in ('left', 'back', 'fullscreen', 'lecturer'));

        create table exam_av_sessions (
            id serial primary key,
            attempt_id integer not null references exam_attempts(id) on delete cascade,
            requested_by integer references users(id) on delete set null,
            kind varchar(5) not null check (kind in ('video', 'audio', 'both')),
            status varchar(9) not null default 'requested'
                check (status in ('requested', 'offered', 'answered', 'stopped', 'failed')),
            offer text,
            answer text,
            note varchar(200),
            created_at timestamptz not null default now(),
            updated_at timestamptz not null default now()
        );
        create index exam_av_sessions_attempt_idx on exam_av_sessions (attempt_id);
        create unique index exam_av_sessions_one_live on exam_av_sessions (attempt_id)
            where status in ('requested', 'offered', 'answered');

        create table rate_limits (
            bucket varchar(200) not null,
            window_start timestamptz not null,
            hits integer not null default 0,
            primary key (bucket, window_start)
        );
        """
    )


def downgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        drop table if exists rate_limits;
        drop table if exists exam_av_sessions;
        update exam_attempts set auto_submitted = null where auto_submitted = 'lecturer';
        alter table exam_attempts drop constraint if exists exam_attempts_auto_submitted_check;
        alter table exam_attempts add constraint exam_attempts_auto_submitted_check
            check (auto_submitted in ('left', 'back', 'fullscreen'));
        alter table exam_attempts drop column if exists draft_answers, drop column if exists draft_saved_at;
        """
    )
