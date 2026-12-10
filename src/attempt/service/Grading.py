"""Grading one answer, and writing the attempt record (the md file).

Pure functions on ORM Question objects (options and test cases loaded): no
database access here, so the rules are easy to test and to change.

  mcq           all or nothing: the selected options must be exactly the
                correct ones
  short_answer  marked against its model answers and key words (TextMarking);
                an unsure mark, or a question with neither, waits for a lecturer
  essay         marked on its key points, then always confirmed by a lecturer
  code          run against every test case by a CodeRunner, points split by
                test case weight; without a runner, graded by a lecturer

An unanswered question is worth 0 and never waits for manual grading.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from src.attempt.AttemptSubmitDto import AnswerSubmit
from src.attempt.service import TextMarking
from src.attempt.service.CodeRunner import CodeRunner, same_output
from src.question.models.Question import Question, QuestionType

CENT = Decimal("0.01")
PENDING_MARKER = "<!-- studiamo:pending {ids} -->"
_PENDING_RE = re.compile(r"<!-- studiamo:pending ([\d,]*) -->")
SUGGESTED_MARKER = "<!-- studiamo:suggested {marks} -->"
_SUGGESTED_RE = re.compile(r"<!-- studiamo:suggested ([\d.=,]*) -->")
WRITTEN = (QuestionType.SHORT_ANSWER, QuestionType.ESSAY)


def money(value: Decimal | float | int) -> Decimal:
    """Round to 2 decimals like the numeric(7,2) columns."""
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass
class TestCaseOutcome:
    test_case_id: int
    passed: bool
    hidden: bool
    stdout: str = ""
    error: str | None = None


@dataclass
class GradedAnswer:
    question: Question
    position: int
    points_possible: Decimal
    answer: AnswerSubmit | None
    points_earned: Decimal | None = None        # None = pending manual grading
    test_outcomes: list[TestCaseOutcome] = field(default_factory=list)
    marking: TextMarking.Marking | None = None  # written answers with a model answer or key words

    @property
    def answered(self) -> bool:
        return self.answer is not None

    @property
    def pending(self) -> bool:
        return self.points_earned is None

    @property
    def correct(self) -> bool | None:
        if self.pending:
            return None
        return self.points_earned >= self.points_possible


def grade(
    question: Question,
    answer: AnswerSubmit | None,
    points: Decimal,
    position: int,
    runner: CodeRunner | None,
) -> GradedAnswer:
    result = GradedAnswer(question=question, position=position, points_possible=money(points), answer=answer)
    if answer is None:
        result.points_earned = Decimal("0.00")
        return result

    if question.type == QuestionType.MCQ:
        correct = {o.id for o in question.options if o.is_correct}
        chosen = set(answer.selected_option_ids or [])
        result.points_earned = result.points_possible if chosen == correct else Decimal("0.00")

    elif question.type == QuestionType.CODE and runner is not None and (answer.answer_text or "").strip():
        total_weight = sum((Decimal(t.weight) for t in question.test_cases), Decimal(0))
        passed_weight = Decimal(0)
        for tc in question.test_cases:
            run = runner.run(question.code_language, answer.answer_text, tc.input)
            ok = run.error is None and same_output(run.stdout, tc.expected_output)
            if ok:
                passed_weight += Decimal(tc.weight)
            result.test_outcomes.append(
                TestCaseOutcome(tc.id, ok, tc.is_hidden, stdout=run.stdout, error=run.error)
            )
        result.points_earned = money(result.points_possible * passed_weight / total_weight) if total_weight else Decimal("0.00")

    elif question.type == QuestionType.MCQ or not (answer.answer_text or "").strip():
        result.points_earned = Decimal("0.00")

    elif question.type in WRITTEN:
        result.marking = TextMarking.mark(question.type.value, answer.answer_text, result.points_possible,
                                          question.model_answers or [], question.keywords or [])
        if result.marking and result.marking.sure:
            result.points_earned = min(result.marking.suggested, result.points_possible)
    # unsure written answers, essays, and code without a runner: stay pending

    return result


# ------------------------------------------------------------------ record
def _fence(text: str, lang: str = "") -> str:
    ticks = "````" if "```" in text else "```"
    return f"{ticks}{lang}\n{text.rstrip()}\n{ticks}"


def _quote(text: str) -> str:
    return "\n".join("> " + line for line in text.rstrip().splitlines()) or ">"


def render_record(
    *,
    title: str,
    student_id: int | None,
    attempt_id: int,
    attempt_no: int,
    started_at: datetime,
    submitted_at: datetime,
    graded: list[GradedAnswer],
    late: bool = False,
    guest: str | None = None,
) -> str:
    """The md "attempt record": a snapshot of every question as the student saw
    it, their answer, the correct answer / test results and the points."""
    pending = [g.question.id for g in graded if g.pending]
    earned = sum((g.points_earned or Decimal(0) for g in graded), Decimal(0))
    possible = sum((g.points_possible for g in graded), Decimal(0))

    suggested = {g.question.id: g.marking.suggested for g in graded if g.pending and g.marking}
    out = [
        PENDING_MARKER.format(ids=",".join(map(str, pending))),
        SUGGESTED_MARKER.format(marks=",".join(f"{q}={m}" for q, m in suggested.items())),
        f"# {title} — attempt {attempt_no}",
        "",
        f"- Attempt id: {attempt_id}",
        f"- Guest: {guest}" if guest else f"- Student id: {student_id}",
        f"- Started: {started_at.isoformat()}",
        f"- Submitted: {submitted_at.isoformat()}",
        f"- Points: {money(earned)} / {money(possible)}" + (" (waiting for manual grading)" if pending else ""),
    ]
    if late:
        out.append("- **Submitted after the deadline: answers were not accepted.**")

    for g in sorted(graded, key=lambda x: x.position):
        q = g.question
        status = "pending" if g.pending else f"{g.points_earned} / {g.points_possible}"
        out += ["", f"## Question {g.position + 1} ({q.type.value}, id {q.id}) — {status}", "", q.body_md.rstrip(), ""]

        if q.type == QuestionType.MCQ:
            chosen = set(g.answer.selected_option_ids or []) if g.answer else set()
            out.append("| | Option | Correct |")
            out.append("|---|---|---|")
            for o in q.options:
                label = o.label.replace("|", "\\|").replace("\n", " ")
                out.append(f"| {'☑' if o.id in chosen else '☐'} | {label} | {'✔' if o.is_correct else ''} |")
        else:
            out.append("**Answer:**")
            out.append("")
            if not g.answered or not (g.answer.answer_text or "").strip():
                out.append("_No answer._")
            elif q.type == QuestionType.CODE:
                out.append(_fence(g.answer.answer_text, q.code_language.value if q.code_language else ""))
            else:
                out.append(_quote(g.answer.answer_text))
            if g.test_outcomes:
                out += ["", "| Test | Hidden | Result |", "|---|---|---|"]
                for i, t in enumerate(g.test_outcomes, 1):
                    verdict = "pass" if t.passed else ("error: " + t.error.splitlines()[0] if t.error else "wrong output")
                    out.append(f"| {i} | {'yes' if t.hidden else 'no'} | {verdict.replace('|', '/')} |")

        if q.type in WRITTEN and (q.model_answers or q.keywords):
            out += _marking_lines(g)

        if q.explanation_md:
            out += ["", "**Explanation:**", "", q.explanation_md.rstrip()]

    return "\n".join(out) + "\n"


def _marking_lines(g: GradedAnswer) -> list[str]:
    """What the answer was marked on, for the student and the lecturer: the key
    words found and missing, how close it is to the model answer, the model answer."""
    q, m = g.question, g.marking
    word = "Key points" if q.type == QuestionType.ESSAY else "Key words"
    out = [""]
    if m is not None:
        if q.type == QuestionType.ESSAY:
            out.append(f"- Words: {m.word_count}")
        if m.found or m.missing:
            out.append(f"- {word} found: " + (", ".join(m.found) or "none"))
        if m.missing:
            important = set(m.missing_important)
            out.append(f"- {word} missing: " + ", ".join(k + (" (important)" if k in important else "") for k in m.missing))
        if m.similarity is not None:
            out.append(f"- Close to the model answer: {round(m.similarity * 100)} %")
        if g.pending:
            out.append("- Mark: checked by a lecturer")
    elif q.keywords:
        out.append(f"- {word}: " + ", ".join(k["label"] for k in q.keywords))
    if q.model_answers:
        out += ["", "**Model answer:**", "", _quote(q.model_answers[0])]
    return out


def suggested_marks(record: str) -> dict[int, Decimal]:
    """The automatic suggestion for each written answer left to a lecturer."""
    match = _SUGGESTED_RE.search(record)
    if not match or not match.group(1):
        return {}
    pairs = (p.split("=") for p in match.group(1).split(",") if "=" in p)
    return {int(q): Decimal(m) for q, m in pairs}


def pending_ids(record: str) -> list[int]:
    """Question ids still waiting for manual grading, read back from a record."""
    match = _PENDING_RE.search(record)
    if not match or not match.group(1):
        return []
    return [int(x) for x in match.group(1).split(",")]


def append_manual_grading(record: str, points: dict[int, Decimal], grader_id: int, comment_md: str | None) -> str:
    """Record the lecturer's points and clear the pending marker."""
    record = _PENDING_RE.sub(PENDING_MARKER.format(ids=""), record, count=1)
    record = _SUGGESTED_RE.sub(SUGGESTED_MARKER.format(marks=""), record, count=1)
    lines = ["", "## Manual grading", "", f"- Graded by user {grader_id}"]
    lines += [f"- Question {qid}: {p}" for qid, p in points.items()]
    if comment_md:
        lines += ["", comment_md.rstrip()]
    return record.rstrip("\n") + "\n" + "\n".join(lines) + "\n"


# ------------------------------------------------------- reading a record back
_QUESTION_RE = re.compile(r"^## Question \d+ \((\w+), id (\d+)\)", re.M)
_MCQ_ROW_RE = re.compile(r"^\| (☑|☐) \| (.*) \| (?:✔)? \|$")
_MANUAL_RE = re.compile(r"^- Question (\d+): ([\d.]+)$", re.M)


def _row_label(label: str) -> str:
    return label.replace("|", "\\|").replace("\n", " ")


def answers_from_record(record: str, questions: list[Question]) -> list[AnswerSubmit]:
    """The answers an older attempt record shows (attempts submitted before
    answers were stored, migration 0030). Options are found by their label,
    or by their place when the labels were edited since."""
    by_id = {q.id: q for q in questions}
    heads = list(_QUESTION_RE.finditer(record))
    out: list[AnswerSubmit] = []
    for i, head in enumerate(heads):
        q = by_id.get(int(head.group(2)))
        if q is None:
            continue
        end = heads[i + 1].start() if i + 1 < len(heads) else len(record)
        block = record[head.end():end]
        cut = block.find("\n## ")      # the manual grading section after the last question
        block = block if cut < 0 else block[:cut]
        if q.type == QuestionType.MCQ:
            rows = [m for m in (_MCQ_ROW_RE.match(line) for line in block.splitlines()) if m]
            labels = {_row_label(o.label): o.id for o in q.options}
            chosen = []
            for index, row in enumerate(rows):
                if row.group(1) != "☑":
                    continue
                option = labels.get(row.group(2))
                if option is None and len(rows) == len(q.options):
                    option = q.options[index].id
                if option is not None:
                    chosen.append(option)
            if chosen:
                out.append(AnswerSubmit(question_id=q.id, selected_option_ids=chosen))
            continue
        at = block.find("**Answer:**")
        if at < 0:
            continue
        lines = block[at:].splitlines()[2:]
        if not lines or lines[0].strip() == "_No answer._":
            continue
        if lines[0].startswith("```"):
            fence = lines[0][:4] if lines[0].startswith("````") else "```"
            body = []
            for line in lines[1:]:
                if line.startswith(fence):
                    break
                body.append(line)
            text = "\n".join(body)
        else:
            body = []
            for line in lines:
                if not line.startswith(">"):
                    break
                body.append(line[2:] if line.startswith("> ") else line[1:])
            text = "\n".join(body)
        if text.strip():
            out.append(AnswerSubmit(question_id=q.id, answer_text=text))
    return out


def manual_points_from_record(record: str) -> dict[str, str]:
    """Points a lecturer gave by hand in an older record ('## Manual grading')."""
    at = record.find("\n## Manual grading")
    if at < 0:
        return {}
    return {qid: points for qid, points in _MANUAL_RE.findall(record[at:])}
