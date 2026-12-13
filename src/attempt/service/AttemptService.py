"""Taking exercises and exams: start, submit, grade, review.

    service = AttemptService(get_db(), LocalMarkdownStore.from_env())

    started = service.start_exercise(student_id=7, exercise_id=2)       # or resumes the open one
    result  = service.submit_exercise(started.attempt.id, 7, AttemptSubmit(answers=[...]))

    started = service.start_exam(student_id=7, exam_id=5)               # picks + shuffles questions
    result  = service.submit_exam(started.attempt.id, 7, AttemptSubmit(answers=[...]))

    # short answers (and code without a CodeRunner) wait for a lecturer:
    service.pending_exam_attempts(exam_id=5)
    service.read_record("exam", attempt_id)                             # the md with the answers
    service.grade_exam_attempt(attempt_id, ManualGrade(points={12: 1.5}), grader_id=lecturer.id)

When an attempt becomes 'graded', the student's mark, exp (exp_ledger +
player_stats.total_exp) and rank are updated in the same transaction.

Exam timing: the deadline is started_at + duration_minutes, and for
scheduled exams never later than closes_at. The exam page counts down from
the time left by the server's clock (never the device's), and saves the
answers every few seconds (save_exam_draft). Network time is not answering
time (#82): answers are saved until DRAFT_GRACE_SECONDS after the deadline
(clock and network delay), and the final submission, which the page sends
by itself at zero, is graded as sent until SUBMIT_GRACE_SECONDS after it,
marked late ('late_submit' event) when it arrives after the deadline. A
submission later than that is graded on the answers saved in time; so is an
abandoned attempt (closed the next time the student starts the exam) and an
attempt the lecturer submits (submit_for_student).
"""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal

import sqlalchemy as sa
from sqlalchemy.orm import Session, selectinload

from src.attempt.AttemptResultDto import (
    AttemptResult,
    ExamAttemptStarted,
    ExerciseAttemptStarted,
    ManualGrade,
    QuestionResultRead,
)
from src.attempt.AttemptStatus import AttemptStatus
from src.attempt.AttemptSubmitDto import AnswerSubmit, AttemptSubmit
from src.attempt.ExamAttempt import ExamAttempt
from src.attempt.ExamAttemptDto import ExamAttemptRead
from src.attempt.ExamAttemptQuestion import ExamAttemptQuestion
from src.attempt.ExerciseAttempt import ExerciseAttempt
from src.attempt.ExerciseAttemptDto import ExerciseAttemptRead
from src.attempt.service import Grading
from src.attempt.service.AttemptErrors import (
    AnswerNotInAttemptError,
    AttemptAlreadySubmittedError,
    AttemptNotAwaitingGradingError,
    AttemptNotFoundError,
    AttemptNotYoursError,
    ExamAttemptsExhaustedError,
    ManualGradeInvalidError,
    NoQuestionsError,
)
from src.attempt.service.CodeRunner import CodeRunner
from src.attempt.service.Grading import GradedAnswer, money
from src.base.Paging import DEFAULT_PAGE_SIZE, clamp
from src.course.modles.Topic import Topic
from src.db.DB import Db
from src.exam.dto.ExamDto import ExamPublic
from src.exam.models.Exam import Exam, ExamKind
from src.exam.models.ExamQuestion import ExamQuestion
from src.exam.service.ExamErrors import ExamNotOpenError, ExamNotPublishedError
from src.exam.service.ExamService import ExamService, is_open
from src.exercise.models.Exercise import Exercise
from src.exercise.models.ExerciseQuestion import ExerciseQuestion
from src.exercise.service.ExerciseErrors import ExerciseNotFoundError, ExerciseNotPublishedError
from src.progress.service.ProgressService import record_exam_result, record_exercise_result
from src.question.dto.QuestionDto import QuestionPublic
from src.question.models.Question import CodeLanguage, Question, QuestionType
from src.question.models.QuestionOption import QuestionOption
from src.question.models.QuestionTestCase import QuestionTestCase
from src.storage.MarkdownStore import MarkdownStore

DRAFT_GRACE_SECONDS = 5     # answers saved after the deadline: clock and network delay only (#82)
SUBMIT_GRACE_SECONDS = 30   # the automatic submit at zero still arrives on a slow connection

Kind = Literal["exercise", "exam"]
AnyAttempt = ExerciseAttempt | ExamAttempt


# what the exam page reports (src/static/js/exam-guard.js), kept on the attempt
INTEGRITY_EVENTS = {"started_fullscreen", "no_fullscreen", "left_fullscreen", "left_window", "back", "leave_link",
                    "copy", "paste", "context_menu", "page_closed", "small_window", "av_denied", "av_failed",
                    # why the camera/microphone could not start (#86)
                    "av_blocked", "av_no_device", "av_in_use", "av_in_app", "av_unsupported"}
INTEGRITY_AUTO = {"left", "back", "fullscreen"}   # sent by the exam page ('lecturer' is set by submit_for_student)
MAX_DRAFT_TEXT = 20_000   # characters kept per saved written answer
MAX_EVENTS = 200

class AttemptService:
    def __init__(
        self,
        db: Db,
        store: MarkdownStore,
        code_runner: CodeRunner | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        """store keeps the attempt records; code_runner grades code answers
        (None = lecturers grade them); clock is for tests."""
        self._db = db
        self._store = store
        self._runner = code_runner
        self._now = clock or (lambda: datetime.now(UTC))

    # ================================================================ exercises
    def start_exercise(self, student_id: int, exercise_id: int) -> ExerciseAttemptStarted:
        """Open a new attempt, or return the student's unfinished one."""
        with self._db.session() as session:
            exercise = session.get(Exercise, exercise_id, with_for_update=True)
            if exercise is None:
                raise ExerciseNotFoundError(exercise_id)
            if not exercise.published:
                raise ExerciseNotPublishedError(exercise_id)
            questions = self._exercise_questions(session, exercise_id)
            if not questions:
                raise NoQuestionsError(f"Exercise {exercise_id}")

            attempt = session.scalars(
                sa.select(ExerciseAttempt).where(
                    ExerciseAttempt.student_id == student_id,
                    ExerciseAttempt.exercise_id == exercise_id,
                    ExerciseAttempt.status == AttemptStatus.IN_PROGRESS,
                )
            ).first()
            resumed = attempt is not None
            if attempt is None:
                last = session.scalar(
                    sa.select(sa.func.max(ExerciseAttempt.attempt_no)).where(
                        ExerciseAttempt.student_id == student_id, ExerciseAttempt.exercise_id == exercise_id
                    )
                )
                attempt = ExerciseAttempt(student_id=student_id, exercise_id=exercise_id, attempt_no=(last or 0) + 1)
                session.add(attempt)
                session.flush()
                session.refresh(attempt)

            return ExerciseAttemptStarted(
                attempt=ExerciseAttemptRead.model_validate(attempt),
                questions=[QuestionPublic.model_validate(q) for q in questions],
                resumed=resumed,
            )

    def submit_exercise(self, attempt_id: int, student_id: int, data: AttemptSubmit) -> AttemptResult:
        with self._db.session() as session:
            attempt = self._own_open_attempt(session, ExerciseAttempt, attempt_id, student_id)
            exercise = session.get(Exercise, attempt.exercise_id)
            questions = self._exercise_questions(session, exercise.id)
            graded = self._grade_all(questions, {q.id: Decimal(q.points) for q in questions}, data.answers)
            return self._finish(session, "exercise", attempt, exercise.title, graded, late=False)

    def get_exercise_attempt(self, attempt_id: int) -> ExerciseAttemptRead:
        with self._db.session() as session:
            return ExerciseAttemptRead.model_validate(self._find(session, ExerciseAttempt, attempt_id))

    def list_exercise_attempts(
        self, student_id: int, exercise_id: int | None = None, limit: int = DEFAULT_PAGE_SIZE, offset: int = 0
    ) -> list[ExerciseAttemptRead]:
        """A student's exercise attempts, newest first."""
        limit, offset = clamp(limit, offset)
        query = sa.select(ExerciseAttempt).where(ExerciseAttempt.student_id == student_id)
        if exercise_id is not None:
            query = query.where(ExerciseAttempt.exercise_id == exercise_id)
        with self._db.session() as session:
            rows = session.scalars(
                query.order_by(ExerciseAttempt.started_at.desc(), ExerciseAttempt.id.desc()).limit(limit).offset(offset)
            ).all()
            return [ExerciseAttemptRead.model_validate(r) for r in rows]

    def pending_exercise_attempts(self, course_id: int | None = None) -> list[ExerciseAttemptRead]:
        """Exercise attempts waiting for manual grading, oldest first."""
        query = sa.select(ExerciseAttempt).where(ExerciseAttempt.status == AttemptStatus.SUBMITTED)
        if course_id is not None:
            query = (
                query.join(Exercise, Exercise.id == ExerciseAttempt.exercise_id)
                .join(Topic, Topic.id == Exercise.topic_id)
                .where(Topic.course_id == course_id)
            )
        with self._db.session() as session:
            rows = session.scalars(query.order_by(ExerciseAttempt.submitted_at)).all()
            return [ExerciseAttemptRead.model_validate(r) for r in rows]

    def grade_exercise_attempt(self, attempt_id: int, grade: ManualGrade, grader_id: int) -> AttemptResult:
        with self._db.session() as session:
            attempt = self._find(session, ExerciseAttempt, attempt_id, for_update=True)
            exercise = session.get(Exercise, attempt.exercise_id)
            questions = self._exercise_questions(session, exercise.id, active_only=False)
            possible = {q.id: money(q.points) for q in questions}
            return self._grade_manually(session, "exercise", attempt, possible, grade, grader_id)

    # ==================================================================== exams
    def start_exam(self, student_id: int | None, exam_id: int, *, guest_id: int | None = None) -> ExamAttemptStarted:
        """Open a new attempt (drawing its questions), or resume the unfinished one.
        guest_id: a guest who joined with the exam's code (student_id is then ignored)."""
        owner = (ExamAttempt.guest_id == guest_id) if guest_id is not None else (ExamAttempt.student_id == student_id)
        with self._db.session() as session:
            exam = ExamService.find(session, exam_id, for_update=True)  # serialises starts
            if not exam.published:
                raise ExamNotPublishedError(exam_id)
            now = self._now()

            attempt = session.scalars(
                sa.select(ExamAttempt).where(
                    owner,
                    ExamAttempt.exam_id == exam_id,
                    ExamAttempt.status == AttemptStatus.IN_PROGRESS,
                )
            ).first()
            if attempt is not None and self._is_late(exam, attempt, now):
                self._close_expired(session, exam, attempt)
                attempt = None
            if attempt is not None:
                return self._exam_started(session, exam, attempt, resumed=True)

            # refusals are raised after the session commits, so an expired
            # attempt closed above stays closed. Attempts count per email: a
            # student's and a guest's with the same email are the same person's.
            used = session.scalar(
                sa.select(sa.func.count())
                .select_from(ExamAttempt)
                .where(self._same_email(exam_id, student_id, guest_id), ExamAttempt.exam_id == exam_id)
            )
            pool = ExamService.pool_question_ids(session, exam)
            ext = self._extension(session, exam, student_id, guest_id, now)   # reopened for this person by an admin
            allowed = None if exam.max_attempts is None else exam.max_attempts + (ext["extra_attempts"] if ext else 0)
            if not (is_open(exam, now) or ext):
                refusal: Exception = ExamNotOpenError(exam_id, exam.opens_at, exam.closes_at)
            elif allowed is not None and used >= allowed:
                refusal = ExamAttemptsExhaustedError(exam_id, allowed)
            elif not pool:
                refusal = NoQuestionsError(f"Exam {exam_id}")
            else:
                started = self._open_exam_attempt(session, exam, None if guest_id is not None else student_id,
                                                  used + 1, pool, guest_id=guest_id,
                                                  closes_at=ext["closes_at"] if ext and ext["closes_at"] > exam.closes_at else None)
                return started
        raise refusal

    @staticmethod
    def _extension(session: Session, exam: Exam, student_id: int | None, guest_id: int | None, now: datetime) -> dict | None:
        """A still-valid extension for this student or guest (by email): more
        attempts and a later closing time, set by an admin (ExamService.extend)."""
        if exam.kind != ExamKind.SCHEDULED or exam.opens_at is None or now < exam.opens_at:
            return None
        if guest_id is not None:
            email = session.scalar(sa.text("select email from exam_guests where id = :g"), {"g": guest_id})
        else:
            email = session.scalar(sa.text("select email from users where id = :u"), {"u": student_id})
        if not email:
            return None
        row = session.execute(sa.text("select extra_attempts, closes_at from exam_extensions where exam_id = :x and email = :e"),
                              {"x": exam.id, "e": email.strip().lower()}).mappings().first()
        return dict(row) if row and row["closes_at"] > now else None

    @staticmethod
    def _same_email(exam_id: int, student_id: int | None, guest_id: int | None):
        """Attempts at this exam by the student or guest, or by the other kind with the same email."""
        from src.exam.models.ExamGuest import ExamGuest
        from src.user.models.User import User

        if guest_id is not None:
            email = sa.select(ExamGuest.email).where(ExamGuest.id == guest_id).scalar_subquery()
            return sa.or_(ExamAttempt.guest_id == guest_id,
                          ExamAttempt.student_id.in_(sa.select(User.id).where(User.email == email)))
        email = sa.select(User.email).where(User.id == student_id).scalar_subquery()
        return sa.or_(ExamAttempt.student_id == student_id,
                      ExamAttempt.guest_id.in_(sa.select(ExamGuest.id).where(ExamGuest.exam_id == exam_id,
                                                                            ExamGuest.email == email)))

    def _open_exam_attempt(
        self, session: Session, exam: Exam, student_id: int | None, attempt_no: int, pool: list[int],
        *, guest_id: int | None = None, closes_at: datetime | None = None,
    ) -> ExamAttemptStarted:
        """Draw the attempt's questions and store them in exam_attempt_questions."""
        rng = random.SystemRandom()
        count = min(exam.questions_per_attempt or len(pool), len(pool))
        chosen = rng.sample(pool, count) if count < len(pool) else list(pool)
        if exam.shuffle_questions:
            rng.shuffle(chosen)

        attempt = ExamAttempt(student_id=student_id, guest_id=guest_id, exam_id=exam.id, attempt_no=attempt_no, closes_at=closes_at)
        session.add(attempt)
        session.flush()
        # the questions as this student gets them (#80): later edits do not reach this attempt
        drawn = self._load_questions(session, chosen)
        points = self._exam_points(session, exam, drawn)
        snaps = {q.id: self._snapshot(q, points[q.id]) for q in drawn}
        session.add_all(
            ExamAttemptQuestion(attempt_id=attempt.id, question_id=qid, position=i, snapshot=snaps.get(qid))
            for i, qid in enumerate(chosen)
        )
        session.flush()
        session.refresh(attempt)
        return self._exam_started(session, exam, attempt, resumed=False)

    def submit_exam(self, attempt_id: int, student_id: int | None, data: AttemptSubmit, *,
                    guest_id: int | None = None, auto_submitted: str | None = None) -> AttemptResult:
        """auto_submitted: 'left' | 'back' | 'fullscreen' when the exam page submitted it by itself."""
        with self._db.session() as session:
            attempt = self._own_open_attempt(session, ExamAttempt, attempt_id, student_id, guest_id=guest_id)
            if auto_submitted in INTEGRITY_AUTO:
                attempt.auto_submitted = auto_submitted
                attempt.integrity_events = [*(attempt.integrity_events or []),
                                            {"type": f"auto_submit_{auto_submitted}", "at": self._now().isoformat()}][-MAX_EVENTS:]
            exam = session.get(Exam, attempt.exam_id)
            now = self._now()
            late = self._is_late(exam, attempt, now)
            deadline = self._deadline(exam, attempt)
            if not late and deadline is not None and now > deadline:   # in the network slack: graded as sent, but noted
                attempt.integrity_events = [*(attempt.integrity_events or []),
                                            {"type": "late_submit", "at": now.isoformat(),
                                             "seconds": int((now - deadline).total_seconds())}][-MAX_EVENTS:]
            questions = self._exam_questions(session, attempt)
            points = self._exam_points(session, exam, questions)
            graded = self._grade_all(questions, points, self._draft(attempt, questions) if late else data.answers)
            if attempt.guest_id is not None:
                self._move_guest_to_account(session, attempt)
            return self._finish(session, "exam", attempt, exam.title, graded, late=late, exam=exam)

    @staticmethod
    def _move_guest_to_account(session: Session, attempt: ExamAttempt) -> None:
        """A guest who joined with the email of a Studiamo account (proved by the
        emailed link) gets the attempt in that account: the result, exp and rank
        count there, and the lecturer sees the student, not a guest."""
        from src.exam.models.ExamGuest import ExamGuest
        from src.user.models.User import User

        guest = session.get(ExamGuest, attempt.guest_id)
        if guest is None or guest.verified_at is None:
            return
        user_id = session.scalar(sa.select(User.id).where(sa.func.lower(User.email) == guest.email.lower()))
        if user_id is None:
            return
        taken = session.scalar(sa.select(sa.func.count()).select_from(ExamAttempt).where(
            ExamAttempt.student_id == user_id, ExamAttempt.exam_id == attempt.exam_id,
            ExamAttempt.attempt_no == attempt.attempt_no))
        if taken:
            return
        attempt.guest_id, attempt.student_id = None, user_id
        session.flush()

    def log_exam_event(self, attempt_id: int, student_id: int | None, event: str, *,
                       guest_id: int | None = None) -> int:
        """Note something the exam page saw (left the tab, left full screen…) on an
        unfinished attempt. Returns how many events the attempt has."""
        if event not in INTEGRITY_EVENTS:
            raise ValueError(f"unknown exam event {event!r}")
        with self._db.session() as session:
            attempt = self._own_open_attempt(session, ExamAttempt, attempt_id, student_id, guest_id=guest_id)
            events = list(attempt.integrity_events or [])
            if len(events) < MAX_EVENTS:
                events.append({"type": event, "at": self._now().isoformat()})
                attempt.integrity_events = events
            return len(events)

    def save_exam_draft(self, attempt_id: int, student_id: int | None, form: dict[str, list[str]], *,
                        guest_id: int | None = None) -> dict:
        """Keep the answers the exam page has so far (form fields q<question id>).
        Refused after the deadline (+ DRAFT_GRACE_SECONDS): what was saved before stays.
        Returns {"saved": bool, "remaining": seconds left or None}."""
        with self._db.session() as session:
            attempt = self._own_open_attempt(session, ExamAttempt, attempt_id, student_id, guest_id=guest_id)
            exam = session.get(Exam, attempt.exam_id)
            now = self._now()
            if self._is_late(exam, attempt, now, grace=DRAFT_GRACE_SECONDS):
                return {"saved": False, "remaining": 0}
            types = dict(session.execute(
                sa.select(Question.id, Question.type).join(ExamAttemptQuestion, ExamAttemptQuestion.question_id == Question.id)
                .where(ExamAttemptQuestion.attempt_id == attempt.id)).all())
            draft = []
            for qid, kind in types.items():
                values = [v for v in form.get(f"q{qid}", []) if v is not None]
                if kind.value == "mcq":
                    ids = sorted({int(v) for v in values if str(v).isdigit()})
                    if ids:
                        draft.append({"question_id": qid, "selected_option_ids": ids})
                else:
                    text = (values[0] if values else "").replace("\r\n", "\n")[:MAX_DRAFT_TEXT]
                    if text.strip():
                        draft.append({"question_id": qid, "answer_text": text})
            attempt.draft_answers = draft
            attempt.draft_saved_at = now
            return {"saved": True, "remaining": self._remaining(exam, attempt, now)}

    def exam_live_status(self, attempt_id: int, student_id: int | None, *, guest_id: int | None = None) -> dict:
        """What the exam page checks every few seconds: the time left by the
        server's clock, whether the attempt is still open (the lecturer may have
        submitted it), and any live watching the lecturer asked for."""
        from src.attempt.ExamAvSession import LIVE_STATUSES, ExamAvSession

        with self._db.session() as session:
            attempt = self._find(session, ExamAttempt, attempt_id)
            mine = attempt.guest_id == guest_id if guest_id is not None else (
                student_id is not None and attempt.student_id == student_id)
            if not mine:
                raise AttemptNotYoursError(attempt_id)
            exam = session.get(Exam, attempt.exam_id)
            live = session.scalars(sa.select(ExamAvSession).where(
                ExamAvSession.attempt_id == attempt.id, ExamAvSession.status.in_(LIVE_STATUSES))).first()
            return {
                "status": attempt.status.value,
                "by_lecturer": attempt.auto_submitted == "lecturer",
                "remaining": self._remaining(exam, attempt, self._now()) if attempt.status == AttemptStatus.IN_PROGRESS else 0,
                "av": None if live is None else {"id": live.id, "kind": live.kind, "status": live.status,
                                                 "answer": live.answer if live.status == "answered" else None},
                # a lecturer has this student's close-up open (#90): a photo every second
                "focus": bool(attempt.focus_until and attempt.focus_until > self._now()) and attempt.status == AttemptStatus.IN_PROGRESS,
            }

    def submit_for_student(self, attempt_id: int) -> AttemptResult:
        """The lecturer ends an unfinished attempt: it is graded on the answers
        the exam page saved. (Who may do it is checked by the route.)"""
        with self._db.session() as session:
            attempt = self._find(session, ExamAttempt, attempt_id, for_update=True)
            if attempt.status != AttemptStatus.IN_PROGRESS:
                raise AttemptAlreadySubmittedError(attempt_id)
            attempt.auto_submitted = "lecturer"
            attempt.integrity_events = [*(attempt.integrity_events or []),
                                        {"type": "auto_submit_lecturer", "at": self._now().isoformat()}][-MAX_EVENTS:]
            exam = session.get(Exam, attempt.exam_id)
            questions = self._exam_questions(session, attempt)
            points = self._exam_points(session, exam, questions)
            graded = self._grade_all(questions, points, self._draft(attempt, questions))
            if attempt.guest_id is not None:
                self._move_guest_to_account(session, attempt)
            return self._finish(session, "exam", attempt, exam.title, graded, late=False, exam=exam)

    @staticmethod
    def _draft(attempt: ExamAttempt, questions: Sequence[Question]) -> list[AnswerSubmit]:
        """The saved answers that still belong to this attempt and can be read."""
        ids = {q.id for q in questions}
        answers = []
        for item in attempt.draft_answers or []:
            try:
                answer = AnswerSubmit.model_validate(item)
            except ValueError:
                continue
            if answer.question_id in ids and all(a.question_id != answer.question_id for a in answers):
                answers.append(answer)
        return answers

    def _remaining(self, exam: Exam, attempt: ExamAttempt, now: datetime) -> int | None:
        deadline = self._deadline(exam, attempt)
        return None if deadline is None else max(0, int((deadline - now).total_seconds()))

    def remark_exam(self, exam_id: int) -> dict:
        """Mark every submitted attempt of an exam again, with the questions'
        current answer keys and the exam's current points (after a correction).
        Points a lecturer gave by hand are kept. Each student's best mark and
        exp follow, up or down. Returns {"attempts": n, "changed": n}."""
        from src.progress.service.ProgressService import settle_exam_mark

        now = self._now()
        with self._db.session() as session:
            exam = ExamService.find(session, exam_id, for_update=True)
            attempts = session.scalars(
                sa.select(ExamAttempt).where(ExamAttempt.exam_id == exam_id,
                                             ExamAttempt.status.in_([AttemptStatus.SUBMITTED, AttemptStatus.GRADED]))
                .order_by(ExamAttempt.id).with_for_update()
            ).all()
            changed, students = 0, set()
            for attempt in attempts:
                self._refresh_snapshots(session, exam, attempt)
                questions = self._exam_questions(session, attempt)
                ids = {q.id for q in questions}
                record = self._store.read(attempt.md_path) if attempt.md_path else ""
                if attempt.answers is None:      # submitted before answers were stored: read them from the record
                    answers = Grading.answers_from_record(record, list(questions))
                    attempt.answers = [a.model_dump(mode="json", exclude_none=True) for a in answers]
                else:
                    answers = [AnswerSubmit.model_validate(a) for a in attempt.answers]
                if not attempt.manual_points and record:
                    attempt.manual_points = Grading.manual_points_from_record(record)
                graded = self._grade_all(questions, self._exam_points(session, exam, questions),
                                         [a for a in answers if a.question_id in ids])
                manual = attempt.manual_points or {}
                for g in graded:      # what a lecturer marked by hand stays
                    if g.pending and str(g.question.id) in manual:
                        g.points_earned = min(money(Decimal(manual[str(g.question.id)])), g.points_possible)
                before = (attempt.status, attempt.points_earned, attempt.points_possible)
                new_record = Grading.render_record(
                    title=exam.title, student_id=attempt.student_id, guest=self._guest_label(session, attempt),
                    attempt_id=attempt.id, attempt_no=attempt.attempt_no, started_at=attempt.started_at,
                    submitted_at=attempt.submitted_at or now, graded=graded, late=False)
                if manual:
                    new_record = new_record.rstrip("\n") + "\n\n## Manual grading\n\n- Kept when re-marked\n" + "".join(
                        f"- Question {q}: {p}\n" for q, p in manual.items())
                attempt.md_path = self._store.save(attempt.md_path or self._record_key("exam", attempt), new_record)
                attempt.points_possible = money(sum((g.points_possible for g in graded), Decimal(0)))
                attempt.points_earned = money(sum((g.points_earned or Decimal(0) for g in graded), Decimal(0)))
                if any(g.pending for g in graded):
                    attempt.status, attempt.score_pct = AttemptStatus.SUBMITTED, None
                else:
                    attempt.status = AttemptStatus.GRADED
                    attempt.score_pct = money(attempt.points_earned * 100 / attempt.points_possible) if attempt.points_possible else Decimal("0.00")
                attempt.remarked_at = now
                changed += (attempt.status, attempt.points_earned, attempt.points_possible) != before
                if attempt.student_id is not None:
                    students.add(attempt.student_id)
            session.flush()
            for student_id in sorted(students):
                settle_exam_mark(session, student_id, exam)
            exam.remarked_at = now
            return {"attempts": len(attempts), "changed": changed}

    def get_exam_attempt(self, attempt_id: int) -> ExamAttemptRead:
        with self._db.session() as session:
            return ExamAttemptRead.model_validate(self._find(session, ExamAttempt, attempt_id))

    def resume_exam(self, attempt_id: int, student_id: int | None, *, guest_id: int | None = None) -> ExamAttemptStarted:
        """The questions of an unfinished attempt again (page reload)."""
        with self._db.session() as session:
            attempt = self._own_open_attempt(session, ExamAttempt, attempt_id, student_id, guest_id=guest_id)
            return self._exam_started(session, session.get(Exam, attempt.exam_id), attempt, resumed=True)

    def list_exam_attempts(
        self, student_id: int, exam_id: int | None = None, limit: int = DEFAULT_PAGE_SIZE, offset: int = 0
    ) -> list[ExamAttemptRead]:
        limit, offset = clamp(limit, offset)
        query = sa.select(ExamAttempt).where(ExamAttempt.student_id == student_id)
        if exam_id is not None:
            query = query.where(ExamAttempt.exam_id == exam_id)
        with self._db.session() as session:
            rows = session.scalars(
                query.order_by(ExamAttempt.started_at.desc(), ExamAttempt.id.desc()).limit(limit).offset(offset)
            ).all()
            return [ExamAttemptRead.model_validate(r) for r in rows]

    def list_attempts_for_exam(self, exam_id: int) -> list[ExamAttemptRead]:
        """Every attempt at one exam (lecturer view), oldest first. Attempts left
        open past their time (the page was closed) are graded first, on the
        answers they saved."""
        with self._db.session() as session:
            exam = session.get(Exam, exam_id)
            if exam is not None:
                now = self._now()
                for attempt in session.scalars(sa.select(ExamAttempt).where(
                        ExamAttempt.exam_id == exam_id, ExamAttempt.status == AttemptStatus.IN_PROGRESS
                ).with_for_update(skip_locked=True)).all():
                    if self._is_late(exam, attempt, now):
                        self._close_expired(session, exam, attempt)
            rows = session.scalars(
                sa.select(ExamAttempt).where(ExamAttempt.exam_id == exam_id).order_by(ExamAttempt.started_at)
            ).all()
            return [ExamAttemptRead.model_validate(r) for r in rows]

    def pending_exam_attempts(self, exam_id: int | None = None, course_id: int | None = None) -> list[ExamAttemptRead]:
        """Exam attempts waiting for manual grading, oldest first."""
        query = sa.select(ExamAttempt).where(ExamAttempt.status == AttemptStatus.SUBMITTED)
        if exam_id is not None:
            query = query.where(ExamAttempt.exam_id == exam_id)
        if course_id is not None:
            query = query.join(Exam, Exam.id == ExamAttempt.exam_id).where(Exam.course_id == course_id)
        with self._db.session() as session:
            rows = session.scalars(query.order_by(ExamAttempt.submitted_at)).all()
            return [ExamAttemptRead.model_validate(r) for r in rows]

    def grade_exam_attempt(self, attempt_id: int, grade: ManualGrade, grader_id: int) -> AttemptResult:
        with self._db.session() as session:
            attempt = self._find(session, ExamAttempt, attempt_id, for_update=True)
            exam = session.get(Exam, attempt.exam_id)
            questions = self._exam_questions(session, attempt)
            possible = {qid: money(p) for qid, p in self._exam_points(session, exam, questions).items()}
            return self._grade_manually(session, "exam", attempt, possible, grade, grader_id, exam=exam)

    # =================================================================== record
    def read_record(self, kind: Kind, attempt_id: int, student_id: int | None = None) -> str:
        """The attempt's md record. Pass student_id to make sure it is theirs.
        Empty string while the attempt is still in progress."""
        model = ExerciseAttempt if kind == "exercise" else ExamAttempt
        with self._db.session() as session:
            attempt = self._find(session, model, attempt_id)
            if student_id is not None and attempt.student_id != student_id:
                raise AttemptNotYoursError(attempt_id)
            md_path = attempt.md_path
        return self._store.read(md_path) if md_path else ""

    # ================================================================== helpers
    @staticmethod
    def _find(session: Session, model: type[AnyAttempt], attempt_id: int, *, for_update: bool = False) -> AnyAttempt:
        attempt = session.get(model, attempt_id, with_for_update=for_update)
        if attempt is None:
            raise AttemptNotFoundError("exercise" if model is ExerciseAttempt else "exam", attempt_id)
        return attempt

    def _own_open_attempt(self, session: Session, model: type[AnyAttempt], attempt_id: int, student_id: int | None,
                          *, guest_id: int | None = None) -> AnyAttempt:
        attempt = self._find(session, model, attempt_id, for_update=True)
        if guest_id is not None:
            if getattr(attempt, "guest_id", None) != guest_id:
                raise AttemptNotYoursError(attempt_id)
        elif student_id is None or attempt.student_id != student_id:
            raise AttemptNotYoursError(attempt_id)
        if attempt.status != AttemptStatus.IN_PROGRESS:
            raise AttemptAlreadySubmittedError(attempt_id)
        return attempt

    @staticmethod
    def _load_questions(session: Session, ids: Sequence[int]) -> list[Question]:
        """Questions with options and test cases, in the order of ids."""
        if not ids:
            return []
        found = {
            q.id: q
            for q in session.scalars(
                sa.select(Question)
                .options(selectinload(Question.options), selectinload(Question.test_cases))
                .where(Question.id.in_(ids))
            )
        }
        return [found[i] for i in ids if i in found]

    def _exercise_questions(self, session: Session, exercise_id: int, *, active_only: bool = True) -> list[Question]:
        query = sa.select(ExerciseQuestion.question_id).where(ExerciseQuestion.exercise_id == exercise_id)
        if active_only:
            query = query.join(Question, Question.id == ExerciseQuestion.question_id).where(Question.is_active)
        ids = list(session.scalars(query.order_by(ExerciseQuestion.position, ExerciseQuestion.question_id)))
        return self._load_questions(session, ids)

    def _exam_questions(self, session: Session, attempt: ExamAttempt, *, live: bool = False) -> list[Question]:
        """The attempt's questions in order: as the student got them (their snapshot,
        #80), or the live questions for attempts started before snapshots, or with
        live=True. Snapshot questions are detached copies, never saved."""
        rows = session.execute(
            sa.select(ExamAttemptQuestion.question_id, ExamAttemptQuestion.snapshot)
            .where(ExamAttemptQuestion.attempt_id == attempt.id)
            .order_by(ExamAttemptQuestion.position)
        ).all()
        loaded = {q.id: q for q in self._load_questions(session, [qid for qid, snap in rows if live or not snap])}
        out: list[Question] = []
        for qid, snap in rows:
            if snap and not live:
                out.append(self._from_snapshot(snap))
            elif qid in loaded:
                out.append(loaded[qid])
        return out

    # --------------------------------------------------------- snapshots (#80)
    @staticmethod
    def _snapshot(q: Question, points: Decimal) -> dict:
        """Everything showing and grading a question needs, as JSON."""
        return {
            "v": 1, "id": q.id, "type": q.type.value, "body_md": q.body_md, "difficulty": q.difficulty,
            "points": str(points), "explanation_md": q.explanation_md, "allow_multiple": bool(q.allow_multiple),
            "code_language": q.code_language.value if q.code_language else None, "starter_code": q.starter_code,
            "model_answers": list(q.model_answers or []), "keywords": list(q.keywords or []),
            "options": [{"id": o.id, "label": o.label, "is_correct": bool(o.is_correct)} for o in q.options],
            "test_cases": [{"id": t.id, "input": t.input, "expected_output": t.expected_output,
                            "is_hidden": bool(t.is_hidden), "weight": str(t.weight)} for t in q.test_cases],
        }

    @staticmethod
    def _from_snapshot(snap: dict) -> Question:
        """A detached Question built from a snapshot (not in any session)."""
        q = Question(
            id=snap["id"], type=QuestionType(snap["type"]), body_md=snap["body_md"], difficulty=snap.get("difficulty"),
            points=Decimal(snap["points"]), explanation_md=snap.get("explanation_md"),
            allow_multiple=bool(snap.get("allow_multiple")), is_active=True,
            code_language=CodeLanguage(snap["code_language"]) if snap.get("code_language") else None,
            starter_code=snap.get("starter_code"), model_answers=list(snap.get("model_answers") or []),
            keywords=list(snap.get("keywords") or []),
        )
        q.options = [QuestionOption(id=o["id"], question_id=q.id, label=o["label"], is_correct=bool(o["is_correct"]))
                     for o in snap.get("options") or []]
        q.test_cases = [QuestionTestCase(id=t["id"], question_id=q.id, input=t["input"], expected_output=t["expected_output"],
                                         is_hidden=bool(t["is_hidden"]), weight=Decimal(t["weight"]))
                        for t in snap.get("test_cases") or []]
        q.snapshot_points = Decimal(snap["points"])   # the points the exam gave it then
        return q

    def _refresh_snapshots(self, session: Session, exam: Exam, attempt: ExamAttempt) -> None:
        """A re-mark applies corrections (#21, #80): the attempt's snapshots take the
        questions and the exam's points as they are now."""
        live = {q.id: q for q in self._exam_questions(session, attempt, live=True)}
        points = self._exam_points(session, exam, list(live.values()))
        for row in session.scalars(sa.select(ExamAttemptQuestion).where(ExamAttemptQuestion.attempt_id == attempt.id)):
            q = live.get(row.question_id)
            if q is not None:
                row.snapshot = self._snapshot(q, points[q.id])
        session.flush()

    @staticmethod
    def _exam_points(session: Session, exam: Exam, questions: Sequence[Question]) -> dict[int, Decimal]:
        """Points per question: the exam's override if any, else the question's own."""
        overrides = dict(
            session.execute(
                sa.select(ExamQuestion.question_id, ExamQuestion.points).where(
                    ExamQuestion.exam_id == exam.id, ExamQuestion.points.is_not(None)
                )
            ).tuples().all()
        )
        return {q.id: (q.snapshot_points if getattr(q, "snapshot_points", None) is not None
                       else Decimal(overrides.get(q.id, q.points))) for q in questions}

    def _exam_started(self, session: Session, exam: Exam, attempt: ExamAttempt, *, resumed: bool) -> ExamAttemptStarted:
        questions = self._exam_questions(session, attempt)
        points = self._exam_points(session, exam, questions)
        rng = random.Random(attempt.id)  # same option order every time the attempt is shown
        public = []
        for q in questions:
            item = QuestionPublic.model_validate(q).model_copy(update={"points": float(points[q.id])})
            if exam.shuffle_options and item.options:
                options = list(item.options)
                rng.shuffle(options)
                item = item.model_copy(update={"options": options})
            public.append(item)
        return ExamAttemptStarted(
            attempt=ExamAttemptRead.model_validate(attempt),
            exam=ExamPublic.model_validate(exam),
            questions=public,
            deadline=self._deadline(exam, attempt),
            resumed=resumed,
            remaining=self._remaining(exam, attempt, self._now()),
            draft={a.question_id: (a.selected_option_ids if a.selected_option_ids else (a.answer_text or ""))
                   for a in self._draft(attempt, questions)},
        )

    @staticmethod
    def _deadline(exam: Exam, attempt: ExamAttempt) -> datetime | None:
        ends = []
        if exam.duration_minutes:
            ends.append(attempt.started_at + timedelta(minutes=exam.duration_minutes))
        if exam.kind == ExamKind.SCHEDULED and exam.closes_at is not None:
            ends.append(max(exam.closes_at, attempt.closes_at or exam.closes_at))   # an extension can close it later
        return min(ends) if ends else None

    def _is_late(self, exam: Exam, attempt: ExamAttempt, now: datetime, *, grace: int = SUBMIT_GRACE_SECONDS) -> bool:
        """Past the deadline plus the slack allowed (the submission's by default)."""
        deadline = self._deadline(exam, attempt)
        return deadline is not None and now > deadline + timedelta(seconds=grace)

    def _close_expired(self, session: Session, exam: Exam, attempt: ExamAttempt) -> None:
        """Finish an abandoned attempt past its deadline, on the answers it saved in time."""
        questions = self._exam_questions(session, attempt)
        graded = self._grade_all(questions, self._exam_points(session, exam, questions), self._draft(attempt, questions))
        if attempt.guest_id is not None:
            self._move_guest_to_account(session, attempt)
        self._finish(session, "exam", attempt, exam.title, graded, late=True, exam=exam)

    def _grade_all(
        self, questions: Sequence[Question], points: dict[int, Decimal], answers: Sequence[AnswerSubmit]
    ) -> list[GradedAnswer]:
        by_question = {a.question_id: a for a in answers}
        unknown = set(by_question) - {q.id for q in questions}
        if unknown:
            raise AnswerNotInAttemptError(min(unknown))
        return [
            Grading.grade(q, by_question.get(q.id), points[q.id], position, self._runner)
            for position, q in enumerate(questions)
        ]

    def _finish(
        self,
        session: Session,
        kind: Kind,
        attempt: AnyAttempt,
        title: str,
        graded: list[GradedAnswer],
        *,
        late: bool,
        exam: Exam | None = None,
    ) -> AttemptResult:
        """Write the record, store the scores, and award exp if nothing is pending."""
        now = self._now()
        if kind == "exam":
            from src.attempt.ExamAvSession import LIVE_STATUSES, ExamAvSession

            session.execute(sa.update(ExamAvSession).where(
                ExamAvSession.attempt_id == attempt.id, ExamAvSession.status.in_(LIVE_STATUSES)
            ).values(status="stopped", updated_at=sa.func.now()))
        record = Grading.render_record(
            title=title,
            student_id=attempt.student_id,
            guest=self._guest_label(session, attempt),
            attempt_id=attempt.id,
            attempt_no=attempt.attempt_no,
            started_at=attempt.started_at,
            submitted_at=now,
            graded=graded,
            late=late,
        )
        attempt.md_path = self._store.save(self._record_key(kind, attempt), record)
        attempt.submitted_at = now
        if kind == "exam":   # kept so the attempt can be marked again after a correction (0030)
            attempt.answers = [g.answer.model_dump(mode="json", exclude_none=True) for g in graded if g.answer is not None]
        attempt.points_possible = money(sum((g.points_possible for g in graded), Decimal(0)))
        attempt.points_earned = money(sum((g.points_earned or Decimal(0) for g in graded), Decimal(0)))
        pending = any(g.pending for g in graded)

        exp = 0
        if pending:
            attempt.status = AttemptStatus.SUBMITTED
            attempt.score_pct = None
        else:
            exp = self._mark_graded(session, kind, attempt, exam)
        session.flush()
        session.refresh(attempt)  # duration_seconds is computed by the database
        return self._result(kind, attempt, graded, exp, pending, late)

    def _mark_graded(self, session: Session, kind: Kind, attempt: AnyAttempt, exam: Exam | None) -> int:
        attempt.status = AttemptStatus.GRADED
        attempt.score_pct = money(attempt.points_earned * 100 / attempt.points_possible)
        if kind == "exercise":
            exercise = session.get(Exercise, attempt.exercise_id)
            return record_exercise_result(session, attempt.student_id, exercise, attempt.attempt_no, attempt.score_pct)
        if attempt.student_id is None:      # a guest: no mark, exp or rank
            return 0
        return record_exam_result(session, attempt.student_id, exam, attempt.score_pct)

    def _grade_manually(
        self,
        session: Session,
        kind: Kind,
        attempt: AnyAttempt,
        possible: dict[int, Decimal],
        grade: ManualGrade,
        grader_id: int,
        *,
        exam: Exam | None = None,
    ) -> AttemptResult:
        if attempt.status != AttemptStatus.SUBMITTED or not attempt.md_path:
            raise AttemptNotAwaitingGradingError(attempt.id)
        record = self._store.read(attempt.md_path)
        pending = Grading.pending_ids(record)
        if set(grade.points) != set(pending):
            raise ManualGradeInvalidError(f"points are needed for exactly these questions: {sorted(pending)}")
        points: dict[int, Decimal] = {}
        for qid, value in grade.points.items():
            value = money(value)
            limit = possible.get(qid, Decimal(0))
            if value < 0 or value > limit:
                raise ManualGradeInvalidError(f"question {qid} is worth between 0 and {limit} points")
            points[qid] = value

        attempt.points_earned = money(attempt.points_earned + sum(points.values(), Decimal(0)))
        if kind == "exam":   # kept when the attempt is marked again
            attempt.manual_points = {**(attempt.manual_points or {}), **{str(q): str(p) for q, p in points.items()}}
        self._store.save(
            attempt.md_path, Grading.append_manual_grading(record, points, grader_id, grade.comment_md)
        )
        exp = self._mark_graded(session, kind, attempt, exam)
        session.flush()
        session.refresh(attempt)
        model = ExerciseAttemptRead if kind == "exercise" else ExamAttemptRead
        return AttemptResult(attempt=model.model_validate(attempt), questions=[], exp_awarded=exp)

    @staticmethod
    def _record_key(kind: Kind, attempt: AnyAttempt) -> str:
        parent = attempt.exercise_id if kind == "exercise" else attempt.exam_id
        owner = attempt.student_id if attempt.student_id is not None else f"guest-{attempt.guest_id}"
        return f"attempts/{kind}/{parent}/{owner}/{attempt.id}.md"

    @staticmethod
    def _guest_label(session: Session, attempt: AnyAttempt) -> str | None:
        guest_id = getattr(attempt, "guest_id", None)
        if guest_id is None:
            return None
        from src.exam.models.ExamGuest import ExamGuest

        g = session.get(ExamGuest, guest_id)
        return f"{g.name} <{g.email}>" if g else f"guest {guest_id}"

    @staticmethod
    def _result(
        kind: Kind, attempt: AnyAttempt, graded: list[GradedAnswer], exp: int, pending: bool, late: bool
    ) -> AttemptResult:
        model = ExerciseAttemptRead if kind == "exercise" else ExamAttemptRead
        questions = []
        for g in graded:
            runs = g.test_outcomes
            questions.append(
                QuestionResultRead(
                    question_id=g.question.id,
                    position=g.position,
                    type=g.question.type,
                    answered=g.answered,
                    points_possible=float(g.points_possible),
                    points_earned=None if g.pending else float(g.points_earned),
                    correct=g.correct,
                    pending_manual=g.pending,
                    test_cases_passed=sum(r.passed for r in runs) if runs else None,
                    test_cases_total=len(runs) if runs else None,
                )
            )
        return AttemptResult(
            attempt=model.model_validate(attempt),
            questions=questions,
            exp_awarded=exp,
            pending_manual=pending,
            late=late,
        )
