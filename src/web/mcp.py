"""MCP server: lets a lecturer's own AI app work on their notes.

    POST /mcp      JSON-RPC 2.0 (MCP "Streamable HTTP", plain JSON answers)
    Authorization: Bearer stm_...      (a key from Settings > AI)

The AI can read the Studiamo Markdown guide, list the lecturer's courses,
check Markdown with the real renderer, and create or update DRAFT notes,
which then go through admin review like any other note. A key always acts as
a lecturer on their own courses: never as an admin, never with a session
cookie (cookies are ignored here, and so is CSRF, which protects cookies).

Tools: get_markdown_guide, list_courses, check_markdown, read_note,
create_topic, save_note, submit_note_for_review, create_exam, list_exams.
Prompt: convert_notes.

create_exam makes the lecturer's own questions (multiple choice, short
answers and essays, the written ones with model answers and key words for
automatic marking) and a scheduled exam from them, the same as Studio > New exam: with a course, or on
its own for students who join with its code. Lecturers publish their own
scheduled exams without review, so it can be published right away.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import Blueprint, Response, current_app, jsonify, request, url_for
from pydantic import ValidationError

from src.base.ServiceErrors import ServiceError
from src.content.StudiamoMarkdown import render
from src.course.dto.NoteDto import NoteCreate, NoteUpdate
from src.course.dto.TopicDto import TopicCreate
from src.exam.dto.ExamDto import ExamCreate
from src.exam.models.Exam import ExamKind
from src.exam.service.ExamService import ExamService
from src.question.dto.QuestionDto import QuestionCreate
from src.question.dto.QuestionOptionDto import QuestionOptionCreate
from src.question.models.Question import QuestionType
from src.progress.service.ExpRules import DEFAULT_EXP
from src.user.models.User import UserRole
from src.user.service.ApiTokenService import ApiTokenService
from src.web import deps

bp = Blueprint("mcp", __name__)

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "studiamo", "title": "Studiamo notes", "version": "1.0.0"}
MAX_NOTE_CHARS = 400_000
MAX_EXAM_QUESTIONS = 200
GUIDE = Path(__file__).resolve().parents[2] / "docs" / "studiamo-markdown.md"

INSTRUCTIONS = (
    "Studiamo is a study platform. Notes are written in Studiamo Markdown: normal Markdown plus code boxes "
    '("""python ... """ that readers can run), file trees, live diagrams and note boxes. Read get_markdown_guide '
    "before writing, check your result with check_markdown, then save it with save_note. Saved notes are drafts: "
    "an admin reviews them before students see them. Keep the author's content and meaning; only change the form. "
    "create_exam makes questions (multiple choice, short answers, essays) and a scheduled exam from them (times are in the platform's time "
    "zone unless they carry an offset); list_exams shows the lecturer's exams and their join codes."
)


class McpError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


# ================================================================== tools
def _schema(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


def _hints(*, read_only: bool, destructive: bool, idempotent: bool) -> dict:
    """All four MCP tool hints, always explicit (hosts and app directories require them).
    openWorldHint is False for every tool: they only touch this Studiamo account's data,
    never the web or other outside services."""
    return {"readOnlyHint": read_only, "destructiveHint": destructive, "idempotentHint": idempotent, "openWorldHint": False}


READ = _hints(read_only=True, destructive=False, idempotent=True)


TOOLS = [
    {"name": "get_markdown_guide", "title": "Studiamo Markdown guide",
     "description": "The full guide to Studiamo Markdown (code boxes, IDE, file trees, live diagrams, note boxes, side by side). Read it before converting notes.",
     "inputSchema": _schema({}, []), "annotations": READ},
    {"name": "list_courses", "title": "My courses",
     "description": "The courses this lecturer can edit, with their topics and notes (ids, titles, review status).",
     "inputSchema": _schema({}, []), "annotations": READ},
    {"name": "check_markdown", "title": "Check Markdown",
     "description": "Render Studiamo Markdown exactly like the site does. Returns the problems found in interactive blocks (fix them before saving) and the section headings.",
     "inputSchema": _schema({"markdown": {"type": "string"}}, ["markdown"]), "annotations": READ},
    {"name": "read_note", "title": "Read a note",
     "description": "The current Markdown of one of the lecturer's notes.",
     "inputSchema": _schema({"note_id": {"type": "integer"}}, ["note_id"]), "annotations": READ},
    {"name": "create_topic", "title": "Create a topic",
     "description": "Add a topic (a week or a chapter) at the end of one of the lecturer's courses.",
     "inputSchema": _schema({"course_id": {"type": "integer"}, "title": {"type": "string", "maxLength": 200}}, ["course_id", "title"]),
     # adds a topic each call
     "annotations": _hints(read_only=False, destructive=False, idempotent=False)},
    {"name": "save_note", "title": "Save a note (draft)",
     "description": "Create a new draft note in a topic (give topic_id), or replace the text of an existing note (give note_id). "
                    "The note is a draft until an admin approves it; changing an approved note sends it back to review.",
     "inputSchema": _schema({"title": {"type": "string", "maxLength": 200}, "markdown": {"type": "string"},
                             "topic_id": {"type": "integer"}, "note_id": {"type": "integer"}}, ["title", "markdown"]),
     # with note_id it replaces the note's text; with topic_id each call makes a new note
     "annotations": _hints(read_only=False, destructive=True, idempotent=False)},
    {"name": "submit_note_for_review", "title": "Submit for review",
     "description": "Send a draft note to the admins for review (they publish it and set its exp).",
     "inputSchema": _schema({"note_id": {"type": "integer"}}, ["note_id"]),
     # asking again changes nothing more
     "annotations": _hints(read_only=False, destructive=False, idempotent=True)},
    {"name": "create_exam", "title": "Create an exam",
     "description": "Create questions and a scheduled exam made of them. A question is multiple choice (options + correct), "
                    "a short answer or an essay. Give written ones model_answers and keywords so they are marked automatically: "
                    "a short answer by 40% closeness to a model answer and 60% key words found (an important key word missing "
                    "caps it at half marks); an essay by its key points, each keyword's weight being its marks, always confirmed "
                    "by a lecturer. Without course_id the exam is on its own: "
                    "students and guests join it with its code (join='anyone', or 'list' for only allowed_emails). "
                    "Give the start as opens_at (ISO 8601; without an offset it is the platform's local time) or opens_in_minutes, "
                    "and the end as closes_at or open_for_minutes (default 120). duration_minutes is the time each student has; "
                    "questions_per_attempt draws that many questions at random from the pool for each student. "
                    "Published at once unless publish=false. Its exp and Xexp are set later by an admin (lecturers cannot); "
                    "students who took it then receive them. Returns the exam id, its join code and its Studio link.",
     "inputSchema": _schema({
         "title": {"type": "string", "maxLength": 200},
         "questions": {"type": "array", "minItems": 1, "maxItems": MAX_EXAM_QUESTIONS, "items": {
             "type": "object", "additionalProperties": False, "required": ["question"],
             "properties": {
                 "type": {"type": "string", "enum": ["mcq", "short_answer", "essay"], "default": "mcq"},
                 "question": {"type": "string", "description": "The question, in Studiamo Markdown"},
                 "options": {"type": "array", "minItems": 2, "maxItems": 10, "items": {"type": "string"}},
                 "correct": {"type": "array", "minItems": 1, "items": {"type": "integer", "minimum": 0},
                             "description": "0-based positions of the correct options"},
                 "model_answers": {"type": "array", "maxItems": 10, "items": {"type": "string"},
                                   "description": "Short answers and essays: answers that earn full marks"},
                 "keywords": {"type": "array", "maxItems": 60, "description": "Short answers: key words; essays: key points", "items": {
                     "type": "object", "additionalProperties": False, "required": ["label"], "properties": {
                         "label": {"type": "string", "maxLength": 120},
                         "words": {"type": "array", "maxItems": 20, "items": {"type": "string"},
                                   "description": "Other ways to say it (synonyms, French or English)"},
                         "weight": {"type": "number", "exclusiveMinimum": 0, "maximum": 100, "default": 1},
                         "important": {"type": "boolean", "default": False}}}},
                 "explanation": {"type": "string", "description": "Shown to students after grading (optional)"},
                 "points": {"type": "number", "exclusiveMinimum": 0, "default": 1}}}},
         "opens_at": {"type": "string"}, "opens_in_minutes": {"type": "integer", "minimum": 0},
         "closes_at": {"type": "string"}, "open_for_minutes": {"type": "integer", "minimum": 1},
         "duration_minutes": {"type": "integer", "minimum": 1},
         "questions_per_attempt": {"type": "integer", "minimum": 1,
                                   "description": "How many questions each student gets, drawn at random from the pool (default: all)"},
         "attempts": {"type": "integer", "minimum": 1, "maximum": 10, "default": 1,
                      "description": "How many attempts each student may make; their best score counts"},
         "course_id": {"type": "integer"},
         "join": {"type": "string", "enum": ["anyone", "list", "off"], "default": "anyone"},
         "allowed_emails": {"type": "array", "items": {"type": "string"}},
         "guest_results": {"type": "string", "enum": ["graded", "manual"], "default": "graded"},
         "entry_check": {"type": "boolean", "default": False,
                         "description": "The lecturer checks each person first (camera, microphone, a video of their room) and lets them in"},
         "shuffle": {"type": "boolean", "default": True},
         "publish": {"type": "boolean", "default": True}}, ["title", "questions"]),
     # makes new questions and a new exam each call
     "annotations": _hints(read_only=False, destructive=False, idempotent=False)},
    {"name": "list_exams", "title": "My exams",
     "description": "The lecturer's exams (on their own and in their courses): times, status, number of questions and join code.",
     "inputSchema": _schema({}, []), "annotations": READ},
]

PROMPTS = [{
    "name": "convert_notes", "title": "Convert my notes to Studiamo",
    "description": "Turn notes you already have (pasted text, Word, slides…) into a Studiamo note.",
    "arguments": [{"name": "notes", "description": "The notes to convert", "required": True},
                  {"name": "topic", "description": "Where to save it (topic name or id), optional", "required": False}],
}]


def _owned_course(user, course_id: int):
    course = deps.course_or_none(course_id)
    if course is None or course.created_by != user.id:
        raise McpError(-32602, f"Course {course_id} is not one of your courses")
    return course


def _owned_note(user, note_id: int):
    try:
        note = deps.notes().get(note_id)
        topic = deps.topics().get(note.topic_id)
    except ServiceError:
        raise McpError(-32602, f"Note {note_id} does not exist")
    _owned_course(user, topic.course_id)
    return note


def _local_tz() -> ZoneInfo:
    return ZoneInfo(os.getenv("APP_TIMEZONE", "UTC"))


def _when(value, name: str) -> datetime:
    try:
        when = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        raise McpError(-32602, f"{name} is not a date and time (use ISO 8601, e.g. 2026-11-28T14:30)")
    return when.replace(tzinfo=_local_tz()) if when.tzinfo is None else when


def _exam_times(args: dict) -> tuple[datetime, datetime]:
    now = datetime.now(UTC)
    if args.get("opens_at"):
        opens = _when(args["opens_at"], "opens_at")
    else:
        opens = now + timedelta(minutes=int(args.get("opens_in_minutes") or 0))
    if args.get("closes_at"):
        closes = _when(args["closes_at"], "closes_at")
    else:
        closes = opens + timedelta(minutes=int(args.get("open_for_minutes") or 120))
    if closes <= opens:
        raise McpError(-32602, "The exam must close after it opens")
    if closes <= now:
        raise McpError(-32602, "That exam would already be closed")
    return opens, closes


def _question(item, n: int) -> QuestionCreate:
    if not isinstance(item, dict):
        raise McpError(-32602, f"Question {n}: give an object with question, options and correct")
    kind = item.get("type") or "mcq"
    if kind in ("short_answer", "essay"):
        return _written(item, n, kind)
    if kind != "mcq":
        raise McpError(-32602, f"Question {n}: type is mcq, short_answer or essay")
    body = str(item.get("question", "")).strip()
    options = [str(o).strip() for o in item.get("options") or []]
    correct = item.get("correct")
    correct = {correct} if isinstance(correct, int) else set(correct or [])
    if not body:
        raise McpError(-32602, f"Question {n} has no text")
    if len(options) < 2 or not all(options):
        raise McpError(-32602, f"Question {n} needs at least 2 non-empty options")
    if not correct or not all(isinstance(c, int) and 0 <= c < len(options) for c in correct):
        raise McpError(-32602, f"Question {n}: correct must list positions 0 to {len(options) - 1}")
    return QuestionCreate(type=QuestionType.MCQ, body_md=body, points=float(item.get("points") or 1),
                          explanation_md=str(item.get("explanation") or "").strip() or None,
                          allow_multiple=len(correct) > 1,
                          options=[QuestionOptionCreate(label=o, is_correct=i in correct) for i, o in enumerate(options)])


def _written(item: dict, n: int, kind: str) -> QuestionCreate:
    body = str(item.get("question", "")).strip()
    if not body:
        raise McpError(-32602, f"Question {n} has no text")
    if item.get("options") or item.get("correct"):
        raise McpError(-32602, f"Question {n}: only multiple-choice questions have options")
    try:
        return QuestionCreate(type=QuestionType(kind), body_md=body, points=float(item.get("points") or 1),
                              explanation_md=str(item.get("explanation") or "").strip() or None,
                              model_answers=[str(m) for m in item.get("model_answers") or []],
                              keywords=item.get("keywords") or [])
    except ValidationError as exc:
        raise McpError(-32602, f"Question {n}: " + "; ".join(e["msg"] for e in exc.errors())) from None


def _exam_info(exam) -> dict:
    tz = _local_tz()
    return {"exam_id": exam.id, "title": exam.title, "course_id": exam.course_id,
            "opens_at": exam.opens_at.astimezone(tz).isoformat(timespec="minutes") if exam.opens_at else None,
            "closes_at": exam.closes_at.astimezone(tz).isoformat(timespec="minutes") if exam.closes_at else None,
            "duration_minutes": exam.duration_minutes, "questions_per_attempt": exam.questions_per_attempt,
            "published": exam.published,
            "join_code": ExamService.display_code(exam.join_code) if exam.join_enabled and exam.join_code else None,
            "join_mode": exam.join_mode if exam.join_enabled else "off",
            "entry_check": exam.entry_check,
            "exp": exam.max_exp if exam.exp_set_at else "set later by an admin (students who took it get it then)",
            "studio_url": url_for("studio_tests.edit_exam", exam_id=exam.id, _external=True)}


def _create_exam(user, args: dict) -> dict:
    title = str(args.get("title", "")).strip()[:200]
    if not title:
        raise McpError(-32602, "Give the exam a title")
    items = args.get("questions") or []
    if not isinstance(items, list) or not items:
        raise McpError(-32602, "Give at least one question")
    if len(items) > MAX_EXAM_QUESTIONS:
        raise McpError(-32602, f"At most {MAX_EXAM_QUESTIONS} questions per exam")
    course_id = int(args["course_id"]) if args.get("course_id") is not None else None
    if course_id is not None:
        _owned_course(user, course_id)
    join = args.get("join") or "anyone"
    guest_results = args.get("guest_results") or "graded"
    if join not in ("anyone", "list", "off") or guest_results not in ("graded", "manual"):
        raise McpError(-32602, "join is anyone, list or off; guest_results is graded or manual")
    if join == "off" and course_id is None:
        raise McpError(-32602, "An exam without a course is only reachable with its code: use join='anyone' or 'list'")
    emails = [str(e) for e in args.get("allowed_emails") or []]
    if join == "list" and not any("@" in e for e in emails):
        raise McpError(-32602, "join='list' needs allowed_emails")
    opens, closes = _exam_times(args)
    questions = [_question(item, n) for n, item in enumerate(items, 1)]   # check them all before saving any
    shuffle = args.get("shuffle", True) is not False
    duration = int(args["duration_minutes"]) if args.get("duration_minutes") else None
    per_attempt = int(args["questions_per_attempt"]) if args.get("questions_per_attempt") else None
    if per_attempt is not None and not 1 <= per_attempt <= len(questions):
        raise McpError(-32602, f"questions_per_attempt must be between 1 and {len(questions)} (the pool)")
    attempts = int(args.get("attempts") or 1)
    if not 1 <= attempts <= 10:
        raise McpError(-32602, "attempts must be between 1 and 10")
    exam_data = ExamCreate(course_id=course_id, kind=ExamKind.SCHEDULED, title=title, opens_at=opens, closes_at=closes,
                           duration_minutes=duration, shuffle_questions=shuffle, shuffle_options=shuffle,
                           max_attempts=attempts, max_exp=0, question_ids=[0])   # an admin sets the exp
    ids = [deps.questions().create(q, author_id=user.id).id for q in questions]
    exam = deps.exams().create(exam_data.model_copy(update={"question_ids": ids, "questions_per_attempt": per_attempt}),
                              created_by=user.id)
    if join != "off" or args.get("entry_check"):
        exam = deps.exams().set_join(exam.id, enabled=join != "off", mode=join if join != "off" else "anyone",
                                     guest_results=guest_results, emails=emails, entry_check=bool(args.get("entry_check")))
    if args.get("publish", True) is not False:
        deps.review().publish_direct("exam", exam.id, published=True)
    info = _exam_info(deps.exams().get(exam.id))
    info["question_ids"] = ids
    if info["join_code"]:
        info["join_url"] = url_for("join.join", _external=True)
    return info


def _text(value) -> dict:
    return {"content": [{"type": "text", "text": value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2, default=str)}]}


def call_tool(user, name: str, args: dict) -> dict:
    if name == "get_markdown_guide":
        return _text(GUIDE.read_text(encoding="utf-8"))
    if name == "list_courses":
        courses = [c for c in deps.courses().list(limit=100) if c.created_by == user.id]
        data = []
        for c in courses:
            notes = deps.notes().list_for_course(c.id)
            data.append({"course_id": c.id, "code": c.code, "title": c.title, "topics": [
                {"topic_id": t.id, "title": t.title, "notes": [
                    {"note_id": n.id, "title": n.title, "status": "published" if n.published else n.review_status}
                    for n in sorted(notes, key=lambda n: n.position) if n.topic_id == t.id]}
                for t in deps.topics().list_for_course(c.id)]})
        return _text(data or "You have no courses yet. Create one in the Studio first.")
    if name == "check_markdown":
        page = render(str(args.get("markdown", ""))[:MAX_NOTE_CHARS])
        return _text({"problems": page.problems, "sections": [t for _, t in page.toc],
                      "ok": not page.problems})
    if name == "read_note":
        note = _owned_note(user, int(args["note_id"]))
        try:
            text = deps.notes().read_content(note.id)
        except FileNotFoundError:
            text = ""
        return _text({"note_id": note.id, "title": note.title, "markdown": text})
    if name == "create_topic":
        _owned_course(user, int(args["course_id"]))
        existing = deps.topics().list_for_course(int(args["course_id"]))
        topic = deps.topics().create(TopicCreate(course_id=int(args["course_id"]), title=str(args["title"]).strip()[:200] or "New topic",
                                                 position=len(existing)))
        return _text({"topic_id": topic.id, "title": topic.title})
    if name == "save_note":
        markdown = str(args.get("markdown", ""))
        if len(markdown) > MAX_NOTE_CHARS:
            raise McpError(-32602, f"The note is too long (at most {MAX_NOTE_CHARS} characters)")
        title = str(args.get("title", "")).strip()[:200] or "Untitled"
        if args.get("note_id") is not None:
            note = _owned_note(user, int(args["note_id"]))
            deps.notes().save_content(note.id, markdown)
            deps.notes().update(note.id, NoteUpdate(title=title))
            reopened = deps.review().reopen_after_edit("note", note.id)
            note_id = note.id
        else:
            if args.get("topic_id") is None:
                raise McpError(-32602, "Give topic_id (new note) or note_id (existing note)")
            topic = deps.topics().get(int(args["topic_id"]))
            course = _owned_course(user, topic.course_id)
            note = deps.notes().create(NoteCreate(topic_id=topic.id, title=title, position=len(deps.notes().list_for_topic(topic.id)),
                                                  md_path=f"notes/{course.id}/{uuid.uuid4().hex}.md", max_exp=DEFAULT_EXP["note"]))
            deps.notes().save_content(note.id, markdown)
            reopened, note_id = False, note.id
        problems = render(markdown).problems
        return _text({"note_id": note_id, "status": "draft (in review again)" if reopened else "draft",
                      "editor_url": url_for("studio.edit_note", note_id=note_id, _external=True),
                      "problems": problems})
    if name == "submit_note_for_review":
        note = _owned_note(user, int(args["note_id"]))
        try:
            deps.review().submit("note", note.id)
        except ServiceError as exc:
            raise McpError(-32602, str(exc))
        return _text({"note_id": note.id, "status": "pending review"})
    if name == "create_exam":
        return _text(_create_exam(user, args))
    if name == "list_exams":
        exams = list(deps.exams().list_standalone(created_by=user.id))
        for c in deps.courses().list(limit=100):
            if c.created_by == user.id:
                exams += [e for e in deps.exams().list_for_course(c.id) if e.kind == ExamKind.SCHEDULED]
        out = []
        for e in sorted(exams, key=lambda e: e.id, reverse=True):
            info = _exam_info(e)
            info["questions"] = deps.exams().pool_size(e.id)
            out.append(info)
        return _text(out or "You have no exams yet.")
    raise McpError(-32602, f"Unknown tool {name!r}")


def get_prompt(name: str, args: dict) -> dict:
    if name != "convert_notes":
        raise McpError(-32602, f"Unknown prompt {name!r}")
    where = f" Save it in this topic: {args['topic']}." if args.get("topic") else " Ask me which topic to save it in (list_courses shows them)."
    text = ("Convert the notes below into one Studiamo note. First call get_markdown_guide. Keep my content and meaning; "
            "use a # title, ## sections, code boxes for code (runnable for Python/JavaScript), file trees for folder "
            "structures, live diagrams where something depends on numbers, and note boxes for key ideas. Check it with "
            "check_markdown and fix every problem, then save it with save_note as a draft." + where + "\n\nMY NOTES:\n\n" + str(args.get("notes", "")))
    return {"description": "Convert notes to Studiamo Markdown", "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}


# =============================================================== protocol
def _user_from_key():
    auth = request.headers.get("Authorization", "")
    if not auth.lower().startswith("bearer "):
        return None
    user_id = ApiTokenService(deps.db()).authenticate(auth[7:].strip())
    if user_id is None:
        return None
    try:
        user = deps.users().get(user_id)
    except ServiceError:
        return None
    return user if UserRole.LECTURER in user.roles else None   # authoring needs the lecturer role


def _handle(msg: dict, user) -> dict | None:
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
        return {"jsonrpc": "2.0", "id": msg.get("id") if isinstance(msg, dict) else None, "error": {"code": -32600, "message": "Invalid request"}}
    method, params, mid = msg["method"], msg.get("params") or {}, msg.get("id")
    if mid is None:                       # a notification: no answer
        return None
    try:
        if method == "initialize":
            asked = params.get("protocolVersion")
            result = {"protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                      "capabilities": {"tools": {"listChanged": False}, "prompts": {"listChanged": False}},
                      "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            try:
                result = call_tool(user, params.get("name", ""), params.get("arguments") or {})
            except McpError as exc:      # tool errors are shown to the model, not protocol errors
                result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
            except (ServiceError, ValueError, KeyError, TypeError) as exc:
                result = {"content": [{"type": "text", "text": f"Could not do that: {exc}"}], "isError": True}
        elif method == "prompts/list":
            result = {"prompts": PROMPTS}
        elif method == "prompts/get":
            result = get_prompt(params.get("name", ""), params.get("arguments") or {})
        elif method in ("resources/list", "resources/templates/list"):
            result = {"resources": []} if method == "resources/list" else {"resourceTemplates": []}
        else:
            raise McpError(-32601, f"Method not found: {method}")
    except McpError as exc:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": exc.code, "message": str(exc)}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


@bp.route("/mcp", methods=["POST", "GET", "DELETE"])
def endpoint():
    origin = request.headers.get("Origin")
    if origin and origin.rstrip("/") != request.host_url.rstrip("/"):
        return jsonify(error="Origin not allowed"), 403        # browsers on other sites (DNS rebinding)
    user = _user_from_key()
    if user is None:
        resp = jsonify(jsonrpc="2.0", id=None, error={"code": -32001, "message": "A valid Studiamo key (Settings > AI) of a lecturer account is needed"})
        resp.status_code = 401
        resp.headers["WWW-Authenticate"] = 'Bearer realm="studiamo"'
        return resp
    if request.method != "POST":
        return Response(status=405, headers={"Allow": "POST"})   # no server-sent event stream
    try:
        payload = request.get_json(force=True)
    except Exception:
        return jsonify(jsonrpc="2.0", id=None, error={"code": -32700, "message": "Parse error"}), 400
    if isinstance(payload, list):
        answers = [a for a in (_handle(m, user) for m in payload) if a is not None]
        return (jsonify(answers), 200) if answers else Response(status=202)
    answer = _handle(payload, user)
    if answer is None:
        return Response(status=202)
    resp = jsonify(answer)
    resp.headers["MCP-Protocol-Version"] = request.headers.get("MCP-Protocol-Version", PROTOCOL_VERSIONS[0])
    return resp


def init_app(app) -> None:
    app.register_blueprint(bp)
    app.config.setdefault("CSRF_EXEMPT_PATHS", set()).add("/mcp")
