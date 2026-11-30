"""The catalogue of official exams (migration 0024) and the review of bank questions.

    exam (GCE A Level) > level (General) > subject (Chemistry) > paper (Paper 1)

    catalog = CatalogService(db)
    catalog.tree()                                  # everything, for the admin page
    catalog.subject_choices(), catalog.paper_choices()   # for the question form
    catalog.save("paper", None, subject_id=4, name="Paper 1", duration_minutes=90,
                 question_count=50, mcq_options=4, sections=parse_sections("Section A | mcq | 50"))
    catalog.delete("subject", 4)                   # its papers too; questions keep, untagged
    fits(question, paper)                           # what does not match the paper, in words
    catalog.pending_questions(); catalog.decide_question(12, approve=False, comment="…")

Admins edit the catalogue; lecturers only pick from it.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from src.base.ServiceErrors import ConflictError, InvalidOperationError, NotFoundError
from src.catalog.models.Official import OfficialExam, OfficialLevel, OfficialPaper, OfficialSubject
from src.db.DB import Db
from src.question.models.Question import Question, QuestionType

LANGUAGES = ("en", "fr", "both")
SOURCES = ("lecturer", "past_paper", "ai_draft")
SECTION_TYPES = ("mcq", "short_answer", "essay", "code", "mixed")
MODELS = {"exam": OfficialExam, "level": OfficialLevel, "subject": OfficialSubject, "paper": OfficialPaper}
PARENT = {"level": "exam_id", "subject": "level_id", "paper": "subject_id"}


class CatalogError(InvalidOperationError):
    """Shown to the admin as it is."""


class CatalogNotFoundError(NotFoundError):
    pass


class CatalogConflictError(ConflictError):
    pass


@dataclass
class PaperNode:
    id: int
    name: str
    duration_minutes: int | None
    question_count: int | None
    mcq_options: int | None
    sections: list
    instructions: str | None
    questions: int = 0          # tagged questions


@dataclass
class SubjectNode:
    id: int
    name: str
    papers: list[PaperNode] = field(default_factory=list)
    questions: int = 0


@dataclass
class LevelNode:
    id: int
    name: str
    subjects: list[SubjectNode] = field(default_factory=list)


@dataclass
class ExamNode:
    id: int
    code: str
    name: str
    language: str
    grading: dict
    levels: list[LevelNode] = field(default_factory=list)


@dataclass(frozen=True)
class SubjectChoice:
    id: int
    label: str              # Chemistry
    group: str              # GCE Advanced Level · General
    exam_code: str


@dataclass(frozen=True)
class PaperChoice:
    id: int
    subject_id: int
    label: str              # Paper 1 · 90 min · 50 questions
    sections: tuple[str, ...]


def parse_sections(text: str) -> list[dict]:
    """One section per line, "name | type | questions"; the type and count may be left out.

    "Section A | mcq | 50" -> {"name": "Section A", "type": "mcq", "questions": 50}
    """
    sections = []
    for n, line in enumerate((text or "").splitlines(), 1):
        if not line.strip():
            continue
        parts = [p.strip() for p in line.split("|")]
        name = parts[0][:60]
        kind = (parts[1].lower().replace(" ", "_") if len(parts) > 1 and parts[1] else "mixed")
        if not name:
            raise CatalogError(f"Section line {n} has no name.")
        if kind not in SECTION_TYPES:
            raise CatalogError(f"Section line {n}: the type must be one of {', '.join(SECTION_TYPES)}.")
        count = None
        if len(parts) > 2 and parts[2]:
            if not parts[2].isdigit() or int(parts[2]) < 1:
                raise CatalogError(f"Section line {n}: the number of questions must be a whole number.")
            count = int(parts[2])
        sections.append({"name": name, "type": kind, "questions": count})
    return sections


def sections_text(sections: list) -> str:
    return "\n".join(" | ".join(str(p) for p in (s["name"], s.get("type") or "", s.get("questions") or "") if p != "").rstrip(" |")
                     for s in sections or [])


def fits(question, paper: PaperNode | OfficialPaper | None) -> list[str]:
    """What keeps a question from fitting a paper, in words (empty: it fits).

    question: anything with type, section, options and subject_id (QuestionRead, or the form's dict).
    """
    if paper is None:
        return []
    get = question.get if isinstance(question, dict) else (lambda k, d=None: getattr(question, k, d))
    problems = []
    qtype = get("type")
    qtype = qtype.value if hasattr(qtype, "value") else qtype
    options = get("options") or []
    if paper.mcq_options and qtype == QuestionType.MCQ.value and len(options) != paper.mcq_options:
        problems.append(f"This paper's multiple-choice questions have {paper.mcq_options} options; this one has {len(options)}.")
    sections = {s["name"]: s for s in paper.sections or []}
    section = (get("section") or "").strip()
    if sections and not section:
        problems.append("Pick the section of the paper this question belongs to.")
    elif sections and section not in sections:
        problems.append(f"\"{section}\" is not a section of this paper ({', '.join(sections)}).")
    elif section in sections:
        kind = sections[section].get("type")
        if kind in ("mcq", "code") and qtype != kind or kind in ("short_answer", "essay") and qtype != "short_answer":
            problems.append(f"{section} is a {kind.replace('_', ' ')} section; this is a {qtype.replace('_', ' ')} question.")
    return problems


class CatalogService:
    def __init__(self, db: Db) -> None:
        self._db = db

    # ----------------------------------------------------------------- read
    def tree(self) -> list[ExamNode]:
        with self._db.session() as s:
            exams = s.scalars(sa.select(OfficialExam).order_by(OfficialExam.sort, OfficialExam.id)).all()
            levels = s.scalars(sa.select(OfficialLevel).order_by(OfficialLevel.sort, OfficialLevel.id)).all()
            subjects = s.scalars(sa.select(OfficialSubject).order_by(OfficialSubject.sort, OfficialSubject.name)).all()
            papers = s.scalars(sa.select(OfficialPaper).order_by(OfficialPaper.sort, OfficialPaper.name)).all()
            by_subject = dict(s.execute(sa.select(Question.subject_id, sa.func.count()).where(Question.subject_id.is_not(None))
                                        .group_by(Question.subject_id)).all())
            by_paper = dict(s.execute(sa.select(Question.paper_id, sa.func.count()).where(Question.paper_id.is_not(None))
                                      .group_by(Question.paper_id)).all())
            nodes = {e.id: ExamNode(e.id, e.code, e.name, e.language, e.grading or {}) for e in exams}
            lv = {}
            for l in levels:
                lv[l.id] = LevelNode(l.id, l.name)
                nodes[l.exam_id].levels.append(lv[l.id])
            sb = {}
            for x in subjects:
                sb[x.id] = SubjectNode(x.id, x.name, questions=by_subject.get(x.id, 0))
                lv[x.level_id].subjects.append(sb[x.id])
            for p in papers:
                sb[p.subject_id].papers.append(PaperNode(p.id, p.name, p.duration_minutes, p.question_count, p.mcq_options,
                                                         p.sections or [], p.instructions, by_paper.get(p.id, 0)))
            return list(nodes.values())

    def subject_choices(self) -> list[SubjectChoice]:
        return [SubjectChoice(x.id, x.name, f"{e.name} · {l.name}", e.code)
                for e in self.tree() for l in e.levels for x in l.subjects]

    def subject_groups(self) -> list[tuple[str, list[SubjectChoice]]]:
        """The subjects grouped by "exam · level", in the catalogue's order (for <optgroup>)."""
        groups: dict[str, list[SubjectChoice]] = {}
        for c in self.subject_choices():
            groups.setdefault(c.group, []).append(c)
        return list(groups.items())

    def paper_choices(self) -> list[PaperChoice]:
        out = []
        for e in self.tree():
            for l in e.levels:
                for x in l.subjects:
                    for p in x.papers:
                        bits = [p.name] + ([f"{p.duration_minutes} min"] if p.duration_minutes else []) \
                               + ([f"{p.question_count} questions"] if p.question_count else [])
                        out.append(PaperChoice(p.id, x.id, " · ".join(bits), tuple(s["name"] for s in p.sections)))
        return out

    def paper(self, paper_id: int | None) -> PaperNode | None:
        if not paper_id:
            return None
        with self._db.session() as s:
            p = s.get(OfficialPaper, paper_id)
            if p is None:
                return None
            return PaperNode(p.id, p.name, p.duration_minutes, p.question_count, p.mcq_options, p.sections or [], p.instructions)

    def subject_of_paper(self, paper_id: int) -> int:
        with self._db.session() as s:
            p = s.get(OfficialPaper, paper_id)
            if p is None:
                raise CatalogNotFoundError(f"Paper {paper_id} does not exist")
            return p.subject_id

    def subject_exists(self, subject_id: int) -> bool:
        with self._db.session() as s:
            return s.get(OfficialSubject, subject_id) is not None

    # ---------------------------------------------------------------- write
    def save(self, kind: str, item_id: int | None, **fields) -> int:
        """Create (item_id None) or update an exam, level, subject or paper. Returns its id."""
        model = MODELS.get(kind)
        if model is None:
            raise CatalogNotFoundError(kind)
        fields = {k: (v.strip() if isinstance(v, str) else v) for k, v in fields.items()}
        if not fields.get("name"):
            raise CatalogError("Give it a name.")
        if kind == "exam":
            fields["code"] = (fields.get("code") or "").upper().replace(" ", "-")[:20]
            if not fields["code"]:
                raise CatalogError("Give the exam a short code, e.g. GCE-AL.")
            if fields.get("language") not in LANGUAGES:
                raise CatalogError("The language is en, fr or both.")
        if kind == "paper":
            for name, low, high in (("duration_minutes", 1, 1440), ("question_count", 1, 500), ("mcq_options", 2, 10)):
                v = fields.get(name)
                if v is not None and not (low <= v <= high):
                    raise CatalogError(f"{name.replace('_', ' ').capitalize()} must be between {low} and {high}.")
        try:
            with self._db.session() as s:
                if item_id is None:
                    parent = PARENT.get(kind)
                    if parent and s.get(MODELS[{"exam_id": "exam", "level_id": "level", "subject_id": "subject"}[parent]],
                                        fields.get(parent) or 0) is None:
                        raise CatalogNotFoundError(f"No {parent.removesuffix('_id')} {fields.get(parent)}")
                    row = model(**fields)
                    s.add(row)
                else:
                    row = s.get(model, item_id)
                    if row is None:
                        raise CatalogNotFoundError(f"{kind} {item_id}")
                    for k, v in fields.items():
                        if k != PARENT.get(kind):        # never moved to another parent
                            setattr(row, k, v)
                s.flush()
                return row.id
        except IntegrityError as exc:
            raise CatalogConflictError(f"There is already a {kind} named \"{fields['name']}\" here"
                                       + (f" (or the code {fields['code']} is taken)" if kind == "exam" else "") + ".") from exc

    def delete(self, kind: str, item_id: int) -> None:
        """Deletes everything under it too. Tagged questions stay in the bank, untagged."""
        model = MODELS.get(kind)
        if model is None:
            raise CatalogNotFoundError(kind)
        with self._db.session() as s:
            if not s.execute(sa.delete(model).where(model.id == item_id)).rowcount:
                raise CatalogNotFoundError(f"{kind} {item_id}")

    # ------------------------------------------------- review of bank questions
    def pending_questions(self) -> list[Question]:
        """Past-paper and AI-drafted questions waiting for an admin, oldest first."""
        with self._db.session() as s:
            rows = s.scalars(sa.select(Question).where(Question.bank_status == "pending").order_by(Question.id)).all()
            s.expunge_all()
            return list(rows)

    def decide_question(self, question_id: int, *, approve: bool, comment: str = "") -> None:
        comment = (comment or "").strip()[:1000]
        if not approve and not comment:
            raise CatalogError("Say what to fix, so the lecturer knows.")
        with self._db.session() as s:
            q = s.get(Question, question_id, with_for_update=True)
            if q is None:
                raise CatalogNotFoundError(f"Question {question_id}")
            q.bank_status, q.bank_comment = ("approved" if approve else "rejected"), (comment or None)
