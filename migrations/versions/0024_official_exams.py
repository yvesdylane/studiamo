"""the catalogue of official exams, and question tags for the question bank

  official_exams     GCE O Level, GCE A Level, HND, BEPC, Probatoire, Baccalauréat…:
                     a short code, a name, its language (en | fr | both) and its
                     grading (jsonb, used by mock papers later)
  official_levels    a level or specialty of an exam: HND Software Engineering, Série C
  official_subjects  a subject of a level: Chemistry, Information Systems
  official_papers    a paper of a subject: Paper 1, with its time, number of
                     questions, number of MCQ options and sections (jsonb
                     [{name, type, questions}]); every field but the name optional
  questions          optional tags: subject_id, paper_id (its subject is the
                     paper's), section, exam_year (none for a lecturer's own
                     question), source 'lecturer' | 'past_paper' | 'ai_draft', and
                     bank_status 'approved' | 'pending' | 'rejected' (+ bank_comment):
                     past-paper and AI-drafted questions wait for an admin

Seeds the exams, their levels and some subjects; papers are added by admins.

Revision ID: 0024
Revises: 0023
Create Date: 2026-11-30
"""

from __future__ import annotations

import json

from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None

GCE_O = {"kind": "letters", "grades": ["A", "B", "C", "D", "E", "U"], "pass": ["A", "B", "C"]}
GCE_A = {"kind": "letters", "grades": ["A", "B", "C", "D", "E", "O", "F"], "pass": ["A", "B", "C", "D", "E"]}
OUT_OF_20 = {"kind": "out_of_20", "pass": 10}
BAC = {"kind": "out_of_20", "pass": 10,
       "mentions": [["Passable", 10], ["Assez bien", 12], ["Bien", 14], ["Très bien", 16]]}

# (code, name, language, grading, {level: [subjects]})
SEED = [
    ("GCE-OL", "GCE Ordinary Level", "en", GCE_O, {"General": [
        "Mathematics", "English Language", "Physics", "Chemistry", "Biology", "Computer Science",
        "Economics", "Geography"]}),
    ("GCE-AL", "GCE Advanced Level", "en", GCE_A, {"General": [
        "Pure Mathematics with Mechanics", "Further Mathematics", "Physics", "Chemistry", "Biology",
        "Computer Science", "Economics", "Literature in English"]}),
    ("HND", "Higher National Diploma (HND)", "both", {}, {"Software Engineering": [
        "Factual Programming and HCI", "Image Processing I", "Information Systems",
        "Introduction to Software Engineering"]}),
    ("BEPC", "BEPC", "fr", OUT_OF_20, {"Général": [
        "Mathématiques", "Français", "Anglais", "Sciences physiques", "SVT", "Histoire-Géographie"]}),
    ("PROBATOIRE", "Probatoire", "fr", OUT_OF_20, {
        "Série C": ["Mathématiques", "Physique", "Chimie", "Français", "Anglais"],
        "Série D": ["Mathématiques", "Physique", "Chimie", "SVT", "Français", "Anglais"]}),
    ("BAC", "Baccalauréat", "fr", BAC, {
        "Série C": ["Mathématiques", "Physique", "Chimie", "Philosophie", "Anglais"],
        "Série D": ["Mathématiques", "Physique", "Chimie", "SVT", "Philosophie", "Anglais"]}),
]


def upgrade() -> None:
    bind = op.get_bind()
    bind.exec_driver_sql(
        """
        create table official_exams (
            id          serial primary key,
            code        varchar(20) not null unique,
            name        varchar(120) not null,
            language    varchar(4) not null default 'en' check (language in ('en', 'fr', 'both')),
            grading     jsonb not null default '{}'::jsonb,
            sort        smallint not null default 0,
            created_at  timestamptz not null default now()
        );
        create table official_levels (
            id       serial primary key,
            exam_id  integer not null references official_exams(id) on delete cascade,
            name     varchar(120) not null,
            sort     smallint not null default 0,
            unique (exam_id, name)
        );
        create table official_subjects (
            id        serial primary key,
            level_id  integer not null references official_levels(id) on delete cascade,
            name      varchar(120) not null,
            sort      smallint not null default 0,
            unique (level_id, name)
        );
        create table official_papers (
            id                serial primary key,
            subject_id        integer not null references official_subjects(id) on delete cascade,
            name              varchar(80) not null,
            duration_minutes  integer check (duration_minutes > 0),
            question_count    integer check (question_count > 0),
            mcq_options       smallint check (mcq_options between 2 and 10),
            sections          jsonb not null default '[]'::jsonb,
            instructions      text,
            sort              smallint not null default 0,
            unique (subject_id, name)
        );

        alter table questions
            add column subject_id   integer references official_subjects(id) on delete set null,
            add column paper_id     integer references official_papers(id) on delete set null,
            add column section      varchar(60),
            add column exam_year    smallint check (exam_year between 1960 and 2100),
            add column source       varchar(12) not null default 'lecturer'
                                    check (source in ('lecturer', 'past_paper', 'ai_draft')),
            add column bank_status  varchar(10) not null default 'approved'
                                    check (bank_status in ('approved', 'pending', 'rejected')),
            add column bank_comment text;
        create index questions_subject_idx on questions (subject_id) where subject_id is not null;
        create index questions_paper_idx on questions (paper_id) where paper_id is not null;
        create index questions_bank_pending_idx on questions (id) where bank_status = 'pending';
        """
    )
    for e_sort, (code, name, language, grading, levels) in enumerate(SEED):
        exam_id = bind.exec_driver_sql(
            "insert into official_exams (code, name, language, grading, sort) values (%s, %s, %s, %s::jsonb, %s) returning id",
            (code, name, language, json.dumps(grading), e_sort)).scalar()
        for l_sort, (level, subjects) in enumerate(levels.items()):
            level_id = bind.exec_driver_sql(
                "insert into official_levels (exam_id, name, sort) values (%s, %s, %s) returning id",
                (exam_id, level, l_sort)).scalar()
            for s_sort, subject in enumerate(subjects):
                bind.exec_driver_sql("insert into official_subjects (level_id, name, sort) values (%s, %s, %s)",
                                     (level_id, subject, s_sort))


def downgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        alter table questions drop column if exists subject_id, drop column if exists paper_id,
            drop column if exists section, drop column if exists exam_year, drop column if exists source,
            drop column if exists bank_status, drop column if exists bank_comment;
        drop table if exists official_papers, official_subjects, official_levels, official_exams;
        """
    )
