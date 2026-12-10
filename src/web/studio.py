"""The studio: where lecturers (their own courses) and admins (every course)
write courses, topics and notes. Exercises and exams: studio_tests.py.

Review (src/review/ReviewService.py): a lecturer cannot publish a note or set
its exp. They submit it for review; an admin sets the exp and approves it.
A lecturer editing an approved note sends it back to review (unpublished).
Admins publish directly.

Notes are written in Studiamo Markdown (src/content/StudiamoMarkdown.py) with
a live preview; the text is saved as an .md file (NoteService + MarkdownStore).
"""

from __future__ import annotations

import json
import uuid

from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, url_for
from flask_babel import gettext as _
from pydantic import ValidationError

from src.content.StudiamoMarkdown import render
from src.course.dto.CourseDto import CourseCreate, CourseUpdate
from src.course.dto.NoteDto import NoteCreate, NoteUpdate
from src.course.dto.TopicDto import TopicCreate, TopicUpdate
from src.course.service.CourseErrors import CourseCodeTakenError
from src.course.service.TopicErrors import NoteNotFoundError, TopicNotFoundError
from src.web import deps
from src.base.ServiceErrors import ServiceError
from src.progress.service.ExpRules import DEFAULT_EXP
from src.web.forms import field_errors
from src.web.security import login_required

bp = Blueprint("studio", __name__, url_prefix="/studio")

MAX_NOTE_CHARS = 400_000

STARTER_NOTE = '''# {title}

A short introduction: what this lesson is about and why it matters.

## What you will learn

- the first idea
- the second idea

## Try it

"""python Try it yourself
numbers = [1, 2, 3]
print([n * 2 for n in numbers])
"""

```note
Readers can change the code and press **Run**.
```
'''


@bp.before_request
@login_required
def _only_authors():
    if not deps.can_author():
        abort(404)


def _next_url(default: str) -> str:
    target = request.form.get("next") or ""
    return target if target.startswith("/studio/") else default


# ------------------------------------------------------------------ courses
@bp.get("/")
def index():
    all_courses = deps.courses().list(limit=100)
    mine = [c for c in all_courses if deps.can_edit_course(c)]
    return render_template("studio/index.html", courses=mine, errors={}, values={}, standalone=_standalone())


def _standalone():
    """Exams without a course: the lecturer's own (all of them for an admin)."""
    return deps.exams().list_standalone(None if deps.is_admin() else g.user.id)


@bp.post("/courses")
def create_course():
    values = {k: request.form.get(k, "").strip() for k in ("code", "title", "description")}
    errors: dict[str, str] = {}
    try:
        data = CourseCreate(code=values["code"], title=values["title"], description=values["description"] or None)
    except ValidationError as exc:
        errors = field_errors(exc)
    else:
        try:
            course = deps.courses().create(data, created_by=g.user.id)
        except CourseCodeTakenError:
            errors["code"] = _("Another course already uses this code.")
        else:
            flash(_('Course %(code)s created. Add its first topic below.', code=course.code))
            return redirect(url_for("studio.course", course_id=course.id))
    mine = [c for c in deps.courses().list(limit=100) if deps.can_edit_course(c)]
    return render_template("studio/index.html", courses=mine, errors=errors, values=values, standalone=_standalone()), 400


@bp.route("/courses/<int:course_id>", methods=["GET", "POST"])
def course(course_id: int):
    course = deps.require_course_editor(course_id)
    errors: dict[str, str] = {}
    if request.method == "POST":
        values = {k: request.form.get(k, "").strip() for k in ("code", "title", "description")}
        try:
            data = CourseUpdate(code=values["code"], title=values["title"], description=values["description"] or None)
            course = deps.courses().update(course_id, data)
            flash(_("Course details saved."))
            return redirect(url_for("studio.course", course_id=course_id))
        except ValidationError as exc:
            errors = field_errors(exc)
        except CourseCodeTakenError:
            errors["code"] = _("Another course already uses this code.")
    parts = []
    notes = deps.notes().list_for_course(course_id)
    for t in deps.topics().list_for_course(course_id):
        parts.append({"topic": t, "notes": sorted([n for n in notes if n.topic_id == t.id], key=lambda n: n.position)})
    return render_template(
        "studio/course.html", course=course, parts=parts, errors=errors,
        exercises=deps.exercises().list_for_course(course_id),
        exams=deps.exams().list_for_course(course_id),
    ), (400 if errors else 200)


@bp.post("/courses/<int:course_id>/delete")
def delete_course(course_id: int):
    course = deps.require_course_editor(course_id)
    if request.form.get("confirm_code", "").strip() != course.code:
        flash(_("Type the course code to confirm. Nothing was deleted."))
        return redirect(url_for("studio.course", course_id=course_id))
    deps.courses().delete(course_id)
    flash(_('Course %(code)s deleted.', code=course.code))
    return redirect(url_for("studio.index"))


# ------------------------------------------------------------------- topics
def _topic_and_course(topic_id: int):
    try:
        topic = deps.topics().get(topic_id)
    except TopicNotFoundError:
        abort(404)
    return topic, deps.require_course_editor(topic.course_id)


@bp.post("/courses/<int:course_id>/topics")
def add_topic(course_id: int):
    deps.require_course_editor(course_id)
    title = request.form.get("title", "").strip()
    existing = deps.topics().list_for_course(course_id)
    try:
        deps.topics().create(TopicCreate(course_id=course_id, title=title, position=len(existing)))
    except ValidationError:
        flash(_("Give the topic a title (up to 200 characters)."))
    return redirect(url_for("studio.course", course_id=course_id) + "#topics")


@bp.post("/topics/<int:topic_id>/rename")
def rename_topic(topic_id: int):
    topic, course = _topic_and_course(topic_id)
    try:
        deps.topics().update(topic_id, TopicUpdate(title=request.form.get("title", "").strip()))
    except ValidationError:
        flash(_("A topic needs a title."))
    return redirect(url_for("studio.course", course_id=course.id) + f"#topic-{topic_id}")


@bp.post("/topics/<int:topic_id>/move")
def move_topic(topic_id: int):
    topic, course = _topic_and_course(topic_id)
    ids = [t.id for t in deps.topics().list_for_course(course.id)]
    i = ids.index(topic_id)
    j = i - 1 if request.form.get("dir") == "up" else i + 1
    if 0 <= j < len(ids):
        ids[i], ids[j] = ids[j], ids[i]
        deps.topics().reorder(course.id, ids)
    return redirect(url_for("studio.course", course_id=course.id) + f"#topic-{topic_id}")


@bp.post("/topics/<int:topic_id>/delete")
def delete_topic(topic_id: int):
    topic, course = _topic_and_course(topic_id)
    deps.topics().delete(topic_id)
    flash(_('Topic “%(title)s” deleted with its notes and exercises.', title=topic.title))
    return redirect(url_for("studio.course", course_id=course.id) + "#topics")


# -------------------------------------------------------------------- notes
def _note_and_course(note_id: int):
    try:
        note = deps.notes().get(note_id)
    except NoteNotFoundError:
        abort(404)
    topic = deps.topics().get(note.topic_id)
    return note, topic, deps.require_course_editor(topic.course_id)


@bp.post("/topics/<int:topic_id>/notes")
def add_note(topic_id: int):
    topic, course = _topic_and_course(topic_id)
    title = request.form.get("title", "").strip() or ("Imported note" if request.form.get("then") == "import" else "New note")
    position = len(deps.notes().list_for_topic(topic_id))
    try:
        note = deps.notes().create(NoteCreate(
            topic_id=topic_id, title=title[:200], position=position,
            md_path=f"notes/{course.id}/{uuid.uuid4().hex}.md", max_exp=DEFAULT_EXP["note"],
        ))
    except ValidationError:
        flash(_("A note needs a title."))
        return redirect(url_for("studio.course", course_id=course.id))
    if request.form.get("then") == "import":   # an empty note, and the import dialog opens
        deps.notes().save_content(note.id, "")
        return redirect(url_for("studio.edit_note", note_id=note.id, **{"import": "1"}))
    deps.notes().save_content(note.id, STARTER_NOTE.format(title=note.title))
    return redirect(url_for("studio.edit_note", note_id=note.id))


@bp.post("/notes/<int:note_id>/move-to")
def move_note_to(note_id: int):
    """Admins: move a note to another topic, of any course (reading progress goes with it)."""
    from src.course.service.TopicErrors import TopicNotFoundError

    if not deps.is_admin():
        abort(404)
    topic_id = request.form.get("topic_id", "")
    try:
        deps.notes().get(note_id)
        target = deps.topics().get(int(topic_id)) if topic_id.isdigit() else None
        if target is None:
            raise TopicNotFoundError(0)
        deps.notes().move(note_id, target.id, len(deps.notes().list_for_topic(target.id)))
    except ServiceError:
        abort(404)
    course = deps.courses().get(target.course_id)
    flash(_("Note moved to %(course)s · %(topic)s. Its readers' progress went with it.", course=course.code, topic=target.title))
    return redirect(url_for("studio.edit_note", note_id=note_id))


@bp.route("/notes/<int:note_id>", methods=["GET", "POST"])
def edit_note(note_id: int):
    note, topic, course = _note_and_course(note_id)
    errors: dict[str, str] = {}
    if request.method == "POST":
        body = request.form.get("body", "").replace("\r\n", "\n")
        if len(body) > MAX_NOTE_CHARS:
            errors["body"] = _('The note is too long (at most %(MAX_NOTE_CHARS)s characters).', MAX_NOTE_CHARS=f'{MAX_NOTE_CHARS:,}')
        admin = deps.is_admin()
        try:
            fields = {"title": request.form.get("title", "").strip()}
            if admin:   # only admins set exp and publish directly
                fields["max_exp"] = int(request.form.get("max_exp") or 0)
            elif (request.form.get("proposed_exp") or "").strip():   # a lecturer only proposes it
                fields["proposed_exp"] = int(request.form["proposed_exp"])
            update = NoteUpdate(**fields)
        except (ValidationError, ValueError) as exc:
            errors.update(field_errors(exc) if isinstance(exc, ValidationError) else {"max_exp": _("Enter a whole number.")})
        if not errors:
            changed = body != _read(note_id) or update.title != note.title
            old_exp = note.max_exp
            deps.notes().save_content(note_id, body)
            note = deps.notes().update(note_id, update)
            msg = _("Saved.")
            if admin and note.max_exp != old_exp:   # everyone who read it gets the new value, up or down
                n = deps.progress().reprice_note(note_id)
                if n:
                    msg += " " + _("The exp of %(n)s student(s) who read it was updated.", n=n)
            if admin:
                deps.review().publish_direct("note", note_id, published=request.form.get("published") == "on")
            elif changed and deps.review().reopen_after_edit("note", note_id):
                msg += " It was approved, so it is hidden again until an admin checks your changes."
            elif request.form.get("action") in ("submit", "withdraw"):
                from src.review.ReviewService import ReviewStateError

                try:
                    if request.form["action"] == "submit":
                        deps.review().submit("note", note_id)
                        msg += " Sent to an admin for review."
                    else:
                        deps.review().withdraw("note", note_id)
                        msg += " Taken out of the review queue."
                except ReviewStateError as exc:
                    msg += f" {exc}."
            problems = render(body).problems
            if problems:
                msg += f" {len(problems)} block problem(s) shown in the preview."
            flash(msg)
            return redirect(url_for("studio.edit_note", note_id=note_id))
        text = body
    else:
        text = _read(note_id)
    page = render(text, source_map=True)
    from src.admin.AdminListService import AdminListService

    return render_template(
        "studio/note_edit.html", note=note, topic=topic, course=course, text=text, page=page, errors=errors,
        all_topics=AdminListService(deps.db()).topics() if deps.is_admin() else [],
        ai=deps.converter().settings(g.user.id), ai_providers=_ai_providers(), open_import=request.args.get("import") == "1",
    ), (400 if errors else 200)


def _ai_providers():
    from src.ai.providers import PROVIDERS

    return PROVIDERS


def _read(note_id: int) -> str:
    try:
        return deps.notes().read_content(note_id)
    except FileNotFoundError:
        return ""


@bp.post("/notes/<int:note_id>/move")
def move_note(note_id: int):
    note, topic, course = _note_and_course(note_id)
    ids = [n.id for n in sorted(deps.notes().list_for_topic(topic.id), key=lambda n: n.position)]
    i = ids.index(note_id)
    j = i - 1 if request.form.get("dir") == "up" else i + 1
    if 0 <= j < len(ids):
        ids[i], ids[j] = ids[j], ids[i]
        deps.notes().reorder(topic.id, ids)
    return redirect(url_for("studio.course", course_id=course.id) + f"#topic-{topic.id}")


@bp.post("/notes/<int:note_id>/publish")
def publish_note(note_id: int):
    """Admins: publish / unpublish. Lecturers: submit for review / withdraw / hide."""
    note, topic, course = _note_and_course(note_id)
    review_action(deps.review(), "note", note_id, note.title, note.published, note.review_status)
    return redirect(_next_url(url_for("studio.course", course_id=course.id) + f"#topic-{topic.id}"))


def review_action(review, kind: str, item_id: int, title: str, published: bool, status: str) -> None:
    """The one publish button: what it does depends on who presses it."""
    from src.review.ReviewService import ReviewStateError

    action = request.form.get("action", "")
    try:
        if deps.is_admin():
            review.publish_direct(kind, item_id, published=not published)
            flash(_('“%(title)s” is now hidden.', title=title) if published else _('“%(title)s” is now published.', title=title))
        elif action == "withdraw" or status == "pending":
            review.withdraw(kind, item_id)
            flash(_('“%(title)s” was taken out of the review queue.', title=title))
        elif published:
            review.hide(kind, item_id)
            flash(_('“%(title)s” is hidden from students. Submit it again to publish it.', title=title))
        else:
            review.submit(kind, item_id)
            flash(_('“%(title)s” was sent to an admin for review.', title=title))
    except (ReviewStateError, ServiceError) as exc:
        flash(str(exc))


@bp.post("/notes/<int:note_id>/delete")
def delete_note(note_id: int):
    note, topic, course = _note_and_course(note_id)
    deps.notes().delete(note_id, delete_content=True)
    flash(_('Note “%(title)s” deleted.', title=note.title))
    return redirect(url_for("studio.course", course_id=course.id) + f"#topic-{topic.id}")


# ------------------------------------------------------------------- import
@bp.post("/notes/<int:note_id>/import")
def import_note(note_id: int):
    """Turn an uploaded file (or pasted text) into Studiamo Markdown for the editor.

    use_ai=1 and a saved API key: the chosen AI (provider=…, else the user's default)
    converts it (src/ai/NoteConverter.py).
    Otherwise: the plain conversion (src/ai/importers.py). Nothing is saved
    here: the editor shows the result, and the lecturer saves it."""
    from src.ai.NoteConverter import AiKeyError
    from src.ai.importers import ImportError_, from_pasted, read_upload

    note, topic, course = _note_and_course(note_id)
    upload = request.files.get("file")
    try:
        if upload is not None and upload.filename:
            doc = read_upload(upload.filename, upload.read(16 * 1024 * 1024))
        elif (request.form.get("text") or "").strip():
            doc = from_pasted(request.form["text"])
        else:
            return jsonify(error=_("Choose a file or paste some text.")), 400
    except ImportError_ as exc:
        return jsonify(error=str(exc)), 400
    use_ai = request.form.get("use_ai") == "1"
    if use_ai:
        try:
            result = deps.converter().convert(g.user.id, doc, title=request.form.get("title") or note.title,
                                              provider=request.form.get("provider") or None)
        except AiKeyError as exc:
            return jsonify(error=str(exc)), 400
        return jsonify(markdown=result.markdown, problems=result.problems, used_ai=True, model=result.model,
                       provider=result.provider)
    if doc.kind == "pdf":
        return jsonify(error=_("PDF files need the AI: add an API key (Claude, Gemini or OpenAI) in Settings > AI assistant, "
                             "or copy the text out of the PDF and paste it.")), 400
    return jsonify(markdown=doc.markdown, problems=render(doc.markdown).problems, used_ai=False, model=None)


# ------------------------------------------------------------------ preview
@bp.post("/preview")
def preview():
    """Live preview for the editors: Studiamo Markdown -> HTML (JSON)."""
    text = (request.form.get("body") or "")[:MAX_NOTE_CHARS]
    page = render(text, source_map=request.form.get("source_map") == "1")
    return jsonify(html=page.html, problems=page.problems, toc=page.toc)


@bp.get("/guide")
def guide():
    from pathlib import Path

    text = (Path(__file__).resolve().parents[2] / "docs" / "studiamo-markdown.md").read_text(encoding="utf-8")
    return render_template("studio/guide.html", page=render(text), source=text)


# ---------------------------------------------------------------- assistant
ASSISTANT_TOOLS = ("list_courses", "read_note", "check_markdown", "get_markdown_guide", "create_topic", "save_note",
                   "submit_note_for_review", "create_exam", "list_exams")


@bp.get("/assistant")
def assistant():
    """A chat with the lecturer's own AI (src/ai/assistant.py), with the MCP tools."""
    return render_template("studio/assistant.html", ai=deps.converter().settings(g.user.id), ai_providers=_ai_providers())


@bp.post("/assistant")
def assistant_send():
    from src.ai.assistant import Message, assistant_chat
    from src.ai.providers import AiKeyError
    from src.web import mcp

    data = request.get_json(silent=True) or {}
    message = str(data.get("message") or "").strip()[:20_000]
    if not message:
        return jsonify(error=_("Write a message first.")), 400
    history = [Message(str(m.get("role")), str(m.get("text") or "")) for m in data.get("history") or [] if isinstance(m, dict)]
    user = deps.users().get(g.user.id)
    actions: list[dict] = []

    def run_tool(name: str, args: dict) -> tuple[str, bool]:
        if name not in ASSISTANT_TOOLS:
            return f"Unknown tool {name!r}", True
        try:
            text = mcp.call_tool(user, name, args)["content"][0]["text"]
        except mcp.McpError as exc:
            return str(exc), True
        except (ServiceError, ValueError, KeyError, TypeError) as exc:
            return f"Could not do that: {exc}", True
        actions.extend(_assistant_action(name, args, text))
        return text, False

    try:
        reply = assistant_chat(deps.converter(), user.id, user.name, history, message,
                               [t for t in mcp.TOOLS if t["name"] in ASSISTANT_TOOLS], run_tool,
                               provider=data.get("provider") or None)
    except AiKeyError as exc:
        return jsonify(error=str(exc), actions=actions), 400
    return jsonify(reply=reply.text, actions=actions, provider=reply.provider, model=reply.model)


def _assistant_action(name: str, args: dict, text: str) -> list[dict]:
    """Links to what the assistant created or changed, shown under its answer."""
    try:
        out = json.loads(text)
    except ValueError:
        return []
    if name == "create_exam":
        code = f" · {_('code')} {out['join_code']}" if out.get("join_code") else ""
        state = _("published") if out.get("published") else _("draft")
        return [{"label": _("Exam “%(title)s” (%(state)s%(code)s)", title=out.get("title", ""), state=state, code=code),
                 "url": url_for("studio_tests.edit_exam", exam_id=out["exam_id"])}]
    if name == "save_note":
        return [{"label": _("Note “%(title)s” (draft)", title=str(args.get("title", ""))),
                 "url": url_for("studio.edit_note", note_id=out["note_id"])}]
    if name == "submit_note_for_review":
        return [{"label": _("Note sent for review"), "url": url_for("studio.edit_note", note_id=out["note_id"])}]
    return []
