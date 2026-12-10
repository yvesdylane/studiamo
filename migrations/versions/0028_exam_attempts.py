"""Timed (scheduled) exams can allow more than one attempt (1 to 10).

The lecturer sets the number on the exam page; the student's best score
counts. Before: exactly one attempt for every scheduled exam.

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-10
"""

from __future__ import annotations

from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
do $$
declare c record;
begin
  -- the old rule was created without a name (exams_check1 on most databases): drop it by what it says
  for c in select conname from pg_constraint
            where conrelid = 'exams'::regclass and contype = 'c' and pg_get_constraintdef(oid) like '%max_attempts%'
  loop
    execute format('alter table exams drop constraint %I', c.conname);
  end loop;
end $$;
alter table exams add constraint exams_scheduled_rules_check
  check (kind = 'system' or (created_by is not null and max_attempts between 1 and 10));
""")


def downgrade() -> None:
    op.execute("""
update exams set max_attempts = 1 where kind = 'scheduled' and max_attempts <> 1;
do $$
declare c record;
begin
  -- the old rule was created without a name (exams_check1 on most databases): drop it by what it says
  for c in select conname from pg_constraint
            where conrelid = 'exams'::regclass and contype = 'c' and pg_get_constraintdef(oid) like '%max_attempts%'
  loop
    execute format('alter table exams drop constraint %I', c.conname);
  end loop;
end $$;
alter table exams add constraint exams_scheduled_rules_check
  check (kind = 'system' or (created_by is not null and coalesce(max_attempts, 0) = 1));
""")
