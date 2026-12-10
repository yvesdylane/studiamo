"""Admin pages for the catalogue of official exams and the review of bank questions
(admin sessions only, like admin.py).

    /admin/catalogue                       the tree: exams > levels > subjects > papers
    /admin/catalogue/<kind>/new?parent=…   add an exam, level, subject or paper
    /admin/catalogue/<kind>/<id>           edit or delete it
    /admin/bank                            past-paper and AI-drafted questions waiting for review
    /admin/bank/<question_id>              POST approve / reject with a comment
"""

from __future__ import annotations

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_babel import gettext as _

from src.base.ServiceErrors import NotFoundError, ServiceError
from src.catalog.service.CatalogService import (
    LANGUAGES, MODELS, SECTION_TYPES, CatalogError, CatalogNotFoundError, fits, parse_sections, sections_text,
)
from src.web import deps
from src.web.security import admin_required

bp = Blueprint("admin_catalog", __name__, url_prefix="/admin")

KIND_NAMES = {"exam": "exam", "level": "level or specialty", "subject": "subject", "paper": "paper"}
PARENT_KIND = {"level": "exam", "subject": "level", "paper": "subject"}


@bp.before_request
@admin_required
def _only_admins():
    return None


def _number(name: str) -> int | None:
    raw = (request.form.get(name) or "").strip()
    if not raw:
        return None
    if not raw.isdigit():
        raise CatalogError(_("%(field)s must be a whole number.", field=name.replace("_", " ").capitalize()))
    return int(raw)


def _fields(kind: str) -> dict:
    f = {"name": request.form.get("name", "")}
    if kind == "exam":
        f.update(code=request.form.get("code", ""), language=request.form.get("language", "en"))
    if kind == "paper":
        f.update(duration_minutes=_number("duration_minutes"), question_count=_number("question_count"),
                 mcq_options=_number("mcq_options"), sections=parse_sections(request.form.get("sections", "")),
                 instructions=(request.form.get("instructions") or "").strip() or None)
    return f


def _find(tree, kind: str, item_id: int):
    """The node and the names above it, for the page's title and crumbs."""
    for e in tree:
        if kind == "exam" and e.id == item_id:
            return e, []
        for l in e.levels:
            if kind == "level" and l.id == item_id:
                return l, [e.name]
            for s in l.subjects:
                if kind == "subject" and s.id == item_id:
                    return s, [e.name, l.name]
                for p in s.papers:
                    if kind == "paper" and p.id == item_id:
                        return p, [e.name, l.name, s.name]
    return None, []


@bp.get("/catalogue")
def catalogue():
    return render_template("admin/catalogue.html", tree=deps.catalog().tree())


@bp.route("/catalogue/<kind>/new", methods=["GET", "POST"])
@bp.route("/catalogue/<kind>/<int:item_id>", methods=["GET", "POST"])
def edit(kind: str, item_id: int | None = None):
    if kind not in MODELS:
        abort(404)
    catalog = deps.catalog()
    tree = catalog.tree()
    node, path = _find(tree, kind, item_id) if item_id else (None, [])
    if item_id and node is None:
        abort(404)
    parent_id = request.values.get("parent", type=int)
    if item_id is None and kind != "exam":
        parent, path = _find(tree, PARENT_KIND[kind], parent_id or 0)
        if parent is None:
            abort(404)
        path = path + [parent.name]
    error = None
    if request.method == "POST":
        try:
            if request.form.get("action") == "delete" and item_id:
                catalog.delete(kind, item_id)
                flash(_("Deleted. Questions tagged with it stay in the bank, without the tag."))
                return redirect(url_for("admin_catalog.catalogue"))
            fields = _fields(kind)
            if item_id is None and kind != "exam":
                fields[{"level": "exam_id", "subject": "level_id", "paper": "subject_id"}[kind]] = parent_id
            new_id = catalog.save(kind, item_id, **fields)
        except CatalogNotFoundError:
            abort(404)
        except ServiceError as exc:
            error = str(exc)
        else:
            flash(_("Saved."))
            return redirect(url_for("admin_catalog.catalogue") + f"#{kind}-{new_id}")
    form = request.form if request.method == "POST" else {
        "name": getattr(node, "name", ""), "code": getattr(node, "code", ""), "language": getattr(node, "language", "en"),
        "duration_minutes": getattr(node, "duration_minutes", None) or "", "question_count": getattr(node, "question_count", None) or "",
        "mcq_options": getattr(node, "mcq_options", None) or "", "sections": sections_text(getattr(node, "sections", [])),
        "instructions": getattr(node, "instructions", None) or ""}
    return render_template("admin/catalogue_edit.html", kind=kind, kind_name=KIND_NAMES[kind], node=node, path=path,
                           parent_id=parent_id, form=form, error=error, languages=LANGUAGES,
                           section_types=SECTION_TYPES), (400 if error else 200)


@bp.get("/bank")
def bank():
    from src.content.StudiamoMarkdown import render

    from src.web.paging import paged_list

    catalog = deps.catalog()
    page = paged_list([q.id for q in catalog.pending_questions()], per_page=20)
    pending = deps.questions().get_many(page.items)
    subjects = {c.id: c for c in catalog.subject_choices()}
    papers = {p.id: catalog.paper(p.id) for p in catalog.paper_choices()}
    authors = {}
    for q in pending:
        if q.author_id not in authors:
            try:
                authors[q.author_id] = deps.users().get_public(q.author_id).name
            except NotFoundError:
                authors[q.author_id] = "?"
    return render_template("admin/bank.html", questions=pending, page=page, subjects=subjects, papers=papers, authors=authors,
                           rendered={q.id: render(q.body_md).html for q in pending},
                           problems={q.id: fits(q, papers.get(q.paper_id)) for q in pending})


@bp.post("/bank/<int:question_id>")
def decide(question_id: int):
    approve = request.form.get("decision") == "approve"
    try:
        deps.catalog().decide_question(question_id, approve=approve, comment=request.form.get("comment", ""))
    except CatalogNotFoundError:
        abort(404)
    except CatalogError as exc:
        flash(str(exc))
    else:
        flash(_("Approved: mock papers can use it.") if approve else _("Sent back to its author with your comment."))
    return redirect(url_for("admin_catalog.bank"))
