"""Pages for long lists: ?page=N in the address, the other arguments (filters,
search) kept on every page link. Shown by partials/pager.html."""

from __future__ import annotations

from dataclasses import dataclass, field

from flask import request, url_for


@dataclass
class Page:
    items: list
    page: int
    per_page: int
    total: int
    endpoint: str = ""
    view_args: dict = field(default_factory=dict)

    @property
    def pages(self) -> int:
        return max(1, -(-self.total // self.per_page))

    @property
    def first(self) -> int:      # 1-based number of the first item shown
        return 0 if not self.total else (self.page - 1) * self.per_page + 1

    @property
    def last(self) -> int:
        return min(self.total, self.page * self.per_page)

    def url(self, page: int, anchor: str = "") -> str:
        args = {k: v for k, v in request.args.items() if k != "page"}
        if page > 1:
            args["page"] = page
        return url_for(self.endpoint or request.endpoint, **{**(self.view_args or request.view_args or {}), **args}) + anchor

    def numbers(self) -> list[int | None]:
        """Page numbers to show: first, last, and two around the current one; None = a gap."""
        wanted = {1, self.pages, *range(self.page - 2, self.page + 3)}
        out, previous = [], 0
        for n in sorted(x for x in wanted if 1 <= x <= self.pages):
            if n - previous > 1:
                out.append(None)
            out.append(n)
            previous = n
        return out


def current_page() -> int:
    raw = request.args.get("page", "1")
    return max(1, int(raw)) if raw.isdigit() else 1


def paged(fetch, count, per_page: int = 25) -> Page:
    """fetch(limit, offset) -> items; count() -> total. A page past the end shows the last one."""
    total = count()
    page = min(current_page(), max(1, -(-total // per_page)))
    return Page(items=fetch(per_page, (page - 1) * per_page), page=page, per_page=per_page, total=total)


def paged_list(items: list, per_page: int = 25) -> Page:
    """The same for a list already in memory (short queues)."""
    total = len(items)
    page = min(current_page(), max(1, -(-total // per_page)))
    return Page(items=items[(page - 1) * per_page: page * per_page], page=page, per_page=per_page, total=total)
