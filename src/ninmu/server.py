"""FastMCP server assembly: 19 focused tools over two upstream services."""

from __future__ import annotations

import re
import textwrap
from datetime import date, datetime, timedelta
from typing import Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from starlette.requests import Request
from starlette.responses import JSONResponse

from ninmu.auth import StaticTokenVerifier
from ninmu.clients.notediscovery import NoteDiscoveryClient, UpstreamError
from ninmu.clients.todo import TodoClient
from ninmu.config import Config

# Todo priority numbers, for terse display in task lists.
# 1 is the highest, 4 is the default.
_PRIORITY_NAMES = {1: "highest", 2: "high", 3: "medium", 4: "default"}

# Views accepted by upstream list_tasks.
_LIST_VIEWS = {"all", "inbox", "today", "upcoming", "someday", "anytime"}


async def _guard(awaitable):
    """Await an upstream call, turning UpstreamError into a ToolError."""
    try:
        return await awaitable
    except UpstreamError as e:
        raise ToolError(str(e)) from e


# Upper bound for note_get output: a full note can dwarf a small local
# model's context, so long contents are clipped.
NOTE_GET_MAX_CHARS = 4000

# NoteDiscovery wraps search hits in this tag to highlight them in the UI.
_SEARCH_MARK_OPEN = '<mark class="search-highlight">'
_SEARCH_MARK_CLOSE = "</mark>"


def _clip(item_count: int, limit: int) -> str:
    """Format a 'more available' notice when results are truncated."""
    if item_count > limit:
        return (
            f" ... ({item_count} total; showing {limit} — narrow with a filter "
            "or pass a larger limit)"
        )
    return ""


def _validate_limit(limit: int, config: Config) -> int:
    """Clamp a requested page size to the configured ceiling."""
    if limit < 1:
        raise ToolError("limit must be a positive integer.")
    return min(limit, config.list_max_limit)


def _validate_offset(offset: int) -> int:
    """Return ``offset`` unchanged, rejecting negative values."""
    if offset < 0:
        raise ToolError("offset must be a non-negative integer.")
    return offset


def _paginate(fetched: list[dict], offset: int, limit: int) -> tuple[list[dict], bool]:
    """Slice one page out of ``fetched`` and report whether more remain."""
    return fetched[offset : offset + limit], len(fetched) > offset + limit


def _next_page_notice(has_more: bool, offset: int, limit: int) -> str:
    """Point at the next page when one exists, else return empty."""
    if has_more:
        return f"\n(more available — pass offset={offset + limit} to see the next page)"
    return ""


def _format_task_line(task: dict) -> str:
    """Format one task as a terse list line shared by all task list views."""
    line = f"- {task['id']} {task.get('title', '(untitled)')}"
    line += f" (project {task.get('project') or 'Inbox'})"
    if task.get("due"):
        line += f" due {task['due']}"
    if task.get("deadline"):
        line += f" deadline {task['deadline']}"
    priority = task.get("priority")
    if priority:
        line += f" [{_PRIORITY_NAMES.get(priority, f'p{priority}')}]"
    if task.get("completed"):
        line += " (done)"
    return line


def _validate_due_date(due_date: str | None) -> str | None:
    """Validate an ISO date/datetime string, returning it unchanged.

    The todo client converts the string into its floating due payload,
    so this only guards against values the client would reject.
    """
    if due_date is None:
        return None
    try:
        datetime.fromisoformat(due_date)
    except ValueError as e:
        raise ToolError(
            f"Invalid due_date: {due_date!r}. Use ISO format, e.g. 2026-04-01."
        ) from e
    return due_date


def _validate_deadline(deadline: str | None) -> str | None:
    """Validate a date-only ``YYYY-MM-DD`` deadline, returning it unchanged."""
    if deadline is None:
        return None
    try:
        date.fromisoformat(deadline)
    except ValueError as e:
        raise ToolError(
            f"Invalid deadline: {deadline!r}. Use a date only, e.g. 2026-04-01."
        ) from e
    return deadline


def _validate_start(start: str | None) -> str | None:
    """Validate a start date or ``"someday"``."""
    if start is None:
        return None
    if start == "someday":
        return start
    try:
        date.fromisoformat(start)
    except ValueError as e:
        raise ToolError(
            f"Invalid start: {start!r}. Use a date, e.g. 2026-04-01, or 'someday'."
        ) from e
    return start


def _validate_recurrence(recurrence: str | None) -> str | None:
    """Validate a non-empty recurrence string."""
    if recurrence is None:
        return None
    if not recurrence.strip():
        raise ToolError("recurrence must not be empty.")
    return recurrence


def _validate_estimate_minutes(estimate_minutes: int | None) -> int | None:
    """Validate an estimate of 1 to 10080 minutes."""
    if estimate_minutes is None:
        return None
    if isinstance(estimate_minutes, bool) or not 1 <= estimate_minutes <= 10080:
        raise ToolError("estimate_minutes must be between 1 and 10080.")
    return estimate_minutes


def _today_in_timezone(timezone_name: str) -> date:
    """Return today's date as seen in the configured IANA timezone."""
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo(timezone_name)).date()


def build_server(
    config: Config,
    todo: Any | None = None,
    notediscovery: Any | None = None,
) -> FastMCP:
    """Build the FastMCP server with all 19 tools.

    Parameters
    ----------
    config : Config
        Loaded configuration (URLs, tokens, limits).
    todo : TodoClient, optional
        Injected client (used by tests); built from config when omitted.
    notediscovery : NoteDiscoveryClient, optional
        Injected client (used by tests); built from config when omitted.

    Returns
    -------
    FastMCP
        The assembled server, ready to be served over streamable HTTP.
    """
    config.validate()
    if todo is None:
        todo = TodoClient(
            config.todo_mcp_url,
            token=config.todo_api_token or "",
            timezone_name=config.timezone_name,
        )
    if notediscovery is None:
        notediscovery = NoteDiscoveryClient(
            config.notediscovery_url, config.notediscovery_api_key
        )

    # Optional bearer auth: enforced only when NINMU_AUTH_TOKEN is set.
    # Unset means an open server, which is acceptable on a trusted LAN.
    auth = StaticTokenVerifier(config.mcp_auth_token) if config.mcp_auth_token else None

    mcp = FastMCP(
        "ninmu",
        auth=auth,
        instructions=textwrap.dedent("""\
            Focused tools for two homelab services:

            Todo app (tasks): `project_list`, `task_create`, `task_list`,
            `task_get`, `task_update`, `task_set_done`, `task_comment`,
            `task_delete`, `task_search`, `task_overview`.
            Task ids and project ids are UUID strings. A task created
            without a project lands in the Inbox. Priority is 1 (highest)
            to 4 (default). `task_delete` moves a task to the Trash.

            NoteDiscovery (notes): `folder_list`, `note_list`, `note_get`,
            `note_search`, `note_create`, `note_append`, `note_edit`,
            `note_move`, `note_delete`.
            `note_list` and `note_search` are paginated; use `folder` to
            scope them and keep `limit` small — responses are terse to save
            context space.
            """),
    )

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_request: Request) -> JSONResponse:
        return JSONResponse({"status": "healthy", "service": "ninmu"})

    # --- Todo tools -----------------------------------------------------

    @mcp.tool(
        name="project_list",
        description="List todo projects (id, name, open task count). Call this first to resolve a project id.",
    )
    async def project_list() -> str:
        projects = await _guard(todo.list_projects())
        if not projects:
            return "No projects found."
        lines = [
            f"- {p['id']} {p.get('name', '(untitled)')} ({p.get('open_count', 0)} open)"
            for p in projects
        ]
        return "Todo projects:\n" + "\n".join(lines)

    @mcp.tool(
        name="task_create",
        description=(
            "Create a task. Optional: project_id (omit for the Inbox), "
            "description, due_date (ISO date, e.g. 2026-04-01), priority "
            "(1 highest, 4 default), deadline (YYYY-MM-DD), start "
            "(YYYY-MM-DD or 'someday'), recurrence (e.g. 'every day'), "
            "estimate_minutes (1-10080). Returns the new task id."
        ),
    )
    async def task_create(
        title: str,
        project_id: str | None = None,
        description: str | None = None,
        due_date: str | None = None,
        priority: int | None = None,
        deadline: str | None = None,
        start: str | None = None,
        recurrence: str | None = None,
        estimate_minutes: int | None = None,
    ) -> str:
        due = _validate_due_date(due_date)
        deadline = _validate_deadline(deadline)
        start = _validate_start(start)
        recurrence = _validate_recurrence(recurrence)
        estimate_minutes = _validate_estimate_minutes(estimate_minutes)
        if priority is not None and not 1 <= priority <= 4:
            raise ToolError("priority must be between 1 (highest) and 4 (default).")
        try:
            task = await todo.create_task(
                title,
                project_id=project_id,
                description=description,
                due_date=due,
                priority=priority,
                deadline=deadline,
                start=start,
                recurrence=recurrence,
                estimate_minutes=estimate_minutes,
            )
        except ValueError as e:
            raise ToolError(str(e)) from e
        extras = [
            part
            for part in (
                description and "description set",
                due and f"due {due[:10]}",
                deadline and f"deadline {deadline}",
                start and f"start {start}",
                recurrence and f"recurrence {recurrence}",
                estimate_minutes is not None and f"estimate {estimate_minutes} min",
                priority is not None and f"priority {priority}",
            )
            if part
        ]
        suffix = f" ({'; '.join(extras)})" if extras else ""
        destination = f" in project {project_id}" if project_id else " in the Inbox"
        return f'Created task {task["id"]} "{title}"{destination}{suffix}.'

    @mcp.tool(
        name="task_list",
        description=(
            "List tasks. Optional: project_id (omit for all projects), "
            "search text, include_done (default hides done tasks), limit, "
            "offset (start at this result, for paging past one page), "
            "priority (1 highest to 4), view (all, inbox, today, upcoming, "
            "someday, anytime), blocked, available, label. With search, "
            "results come from a text search and are filtered by project_id "
            "when given; the other filters apply only without search."
        ),
    )
    async def task_list(
        project_id: str | None = None,
        search: str | None = None,
        include_done: bool = False,
        limit: int | None = None,
        offset: int = 0,
        priority: int | None = None,
        view: str | None = None,
        blocked: bool | None = None,
        available: bool | None = None,
        label: str | None = None,
    ) -> str:
        if priority is not None and not 1 <= priority <= 4:
            raise ToolError("priority must be between 1 (highest) and 4 (default).")
        if view is not None and view not in _LIST_VIEWS:
            raise ToolError(
                f"Invalid view: {view!r}. Use one of: {', '.join(sorted(_LIST_VIEWS))}."
            )
        limit = _validate_limit(
            limit if limit is not None else config.list_default_limit, config
        )
        offset = _validate_offset(offset)
        if search and project_id is not None:
            # Filter before paging, so offset counts filtered results:
            # fetch every match, then slice.
            fetched = await _guard(
                todo.search_tasks(search, include_completed=include_done, limit=None)
            )
            fetched = [t for t in fetched if t.get("project_id") == project_id]
        elif search:
            fetched = await _guard(
                todo.search_tasks(
                    search,
                    include_completed=include_done,
                    limit=offset + limit + 1,  # one probe row: is there a next page?
                )
            )
        else:
            fetched = await _guard(
                todo.list_tasks(
                    project_id=project_id,
                    include_completed=include_done,
                    limit=offset + limit + 1,
                    priority=priority,
                    view=view,
                    blocked=blocked,
                    available=available,
                    label=label,
                )
            )
        tasks, has_more = _paginate(fetched, offset, limit)
        if not tasks:
            return "No matching tasks."
        lines = [_format_task_line(t) for t in tasks]
        return (
            "Tasks:\n" + "\n".join(lines) + _next_page_notice(has_more, offset, limit)
        )

    @mcp.tool(
        name="task_comment",
        description="Add a comment to a task by id.",
    )
    async def task_comment(task_id: str, comment: str) -> str:
        await _guard(todo.add_comment(task_id, comment))
        return f"Comment added to task {task_id}."

    @mcp.tool(
        name="task_search",
        description=(
            "Search tasks across ALL projects by text (title/description). "
            "Use when you know what the task says but not which project holds it. "
            "Optional: include_done, limit, offset (for paging past one page)."
        ),
    )
    async def task_search(
        query: str,
        include_done: bool = False,
        limit: int | None = None,
        offset: int = 0,
    ) -> str:
        limit = _validate_limit(
            limit if limit is not None else config.list_default_limit, config
        )
        offset = _validate_offset(offset)
        fetched = await _guard(
            todo.search_tasks(
                query,
                include_completed=include_done,
                limit=offset + limit + 1,  # one probe row: is there a next page?
            )
        )
        tasks, has_more = _paginate(fetched, offset, limit)
        if not tasks:
            return f'No tasks matching "{query}".'
        lines = [_format_task_line(t) for t in tasks]
        return (
            f'Tasks matching "{query}":\n'
            + "\n".join(lines)
            + _next_page_notice(has_more, offset, limit)
        )

    @mcp.tool(
        name="task_overview",
        description=(
            "Show open tasks that are overdue, due today, or due / due by "
            "deadline within the next days (default 7) across ALL projects. "
            "A task is bucketed by the earliest of its due date and deadline."
        ),
    )
    async def task_overview(days: int = 7) -> str:
        if not 1 <= days <= 30:
            raise ToolError("days must be between 1 and 30.")
        today = _today_in_timezone(config.timezone_name)
        # No due_to: upstream filters by due date only, which would hide
        # deadline-only tasks. Fetch every open task and bucket locally.
        tasks = await _guard(todo.list_tasks(include_completed=False, limit=None))
        horizon = today + timedelta(days=days)
        if not tasks:
            return (
                f"No overdue tasks and nothing due or due by deadline "
                f"in the next {days} days."
            )

        buckets: dict[str, list[str]] = {"overdue": [], "today": [], "upcoming": []}
        for t in tasks:
            relevant_dates: list[date] = []
            for key in ("due", "deadline"):
                try:
                    relevant_dates.append(date.fromisoformat(t[key]))
                except (KeyError, TypeError, ValueError):
                    continue
            if not relevant_dates:
                continue
            earliest = min(relevant_dates)
            if earliest < today:
                buckets["overdue"].append(_format_task_line(t))
            elif earliest == today:
                buckets["today"].append(_format_task_line(t))
            elif earliest <= horizon:
                buckets["upcoming"].append(_format_task_line(t))

        sections = [
            (title, lines)
            for title, lines in (
                ("Overdue:", buckets["overdue"]),
                ("Due today:", buckets["today"]),
                (f"Due within {days} days:", buckets["upcoming"]),
            )
            if lines
        ]
        return "Task overview:\n" + "\n".join(
            title + "\n" + "\n".join(lines) for title, lines in sections
        )

    @mcp.tool(
        name="task_get",
        description="Fetch one task by id: title, description, due date, deadline, start, recurrence, estimate, project, priority, done.",
    )
    async def task_get(task_id: str) -> str:
        task = await _guard(todo.get_task(task_id))
        lines = [f"Task {task['id']}: {task.get('title', '(untitled)')}"]
        if task.get("completed"):
            lines.append("Status: done")
        if task.get("due"):
            lines.append(f"Due: {task['due']}")
        if task.get("deadline"):
            lines.append(f"Deadline: {task['deadline']}")
        if task.get("start"):
            lines.append(f"Start: {task['start']}")
        if task.get("recurrence"):
            lines.append(f"Recurrence: {task['recurrence']}")
        if task.get("estimate_minutes") is not None:
            lines.append(f"Estimate: {task['estimate_minutes']} minutes")
        lines.append(f"Project: {task.get('project') or 'Inbox'}")
        priority = task.get("priority")
        if priority:
            lines.append(f"Priority: {_PRIORITY_NAMES.get(priority, f'p{priority}')}")
        if task.get("labels"):
            lines.append(f"Labels: {', '.join(task['labels'])}")
        if task.get("section"):
            lines.append(f"Section: {task['section']}")
        subtasks = task.get("subtasks") or []
        if subtasks:
            lines.append("Subtasks:")
            for subtask in subtasks:
                mark = "x" if subtask.get("completed") else " "
                lines.append(f"  [{mark}] {subtask.get('title', '(untitled)')}")
        comments = task.get("comments") or []
        if comments:
            lines.append("Recent comments:")
            for comment in comments[-5:]:
                lines.append(f"  - {comment.get('body', '')}")
        description = task.get("description")
        if description:
            lines.extend(["", description])
        return "\n".join(lines)

    @mcp.tool(
        name="task_update",
        description=(
            "Update a task. Only provided fields change. "
            "priority: 1 highest, 4 default. "
            "due_date: ISO date, e.g. 2026-04-01 (do-on date). "
            "deadline: YYYY-MM-DD must-be-done-by date, separate from due_date. "
            "start: YYYY-MM-DD or 'someday'. recurrence: e.g. 'every day'. "
            "estimate_minutes: 1-10080."
        ),
    )
    async def task_update(
        task_id: str,
        title: str | None = None,
        description: str | None = None,
        due_date: str | None = None,
        priority: int | None = None,
        deadline: str | None = None,
        start: str | None = None,
        recurrence: str | None = None,
        estimate_minutes: int | None = None,
    ) -> str:
        due = _validate_due_date(due_date)
        deadline = _validate_deadline(deadline)
        start = _validate_start(start)
        recurrence = _validate_recurrence(recurrence)
        estimate_minutes = _validate_estimate_minutes(estimate_minutes)
        if priority is not None and not 1 <= priority <= 4:
            raise ToolError("priority must be between 1 (highest) and 4 (default).")
        changed: list[str] = []
        if (
            title is not None
            or description is not None
            or priority is not None
            or deadline is not None
            or start is not None
            or recurrence is not None
            or estimate_minutes is not None
        ):
            try:
                await todo.update_task(
                    task_id,
                    title=title,
                    description=description,
                    priority=priority,
                    deadline=deadline,
                    start=start,
                    recurrence=recurrence,
                    estimate_minutes=estimate_minutes,
                )
            except ValueError as e:
                raise ToolError(str(e)) from e
            changed.extend(
                name
                for name, value in (
                    ("title", title),
                    ("description", description),
                    ("priority", priority),
                    ("deadline", deadline),
                    ("start", start),
                    ("recurrence", recurrence),
                    ("estimate_minutes", estimate_minutes),
                )
                if value is not None
            )
        if due is not None:
            await _guard(todo.schedule_task(task_id, due))
            changed.append("due_date")
        if not changed:
            raise ToolError("task_update requires at least one field to change.")
        return f"Task {task_id} updated ({', '.join(changed)})."

    @mcp.tool(
        name="task_move",
        description=(
            "Move one or more tasks to another project by id, or omit "
            "project_id to move them to the Inbox. Pass either task_id "
            "or task_ids (up to 50). Call project_list first to resolve "
            "a project id."
        ),
    )
    async def task_move(
        task_id: str | None = None,
        task_ids: list[str] | None = None,
        project_id: str | None = None,
    ) -> str:
        if bool(task_id) == bool(task_ids):
            raise ToolError("Pass exactly one of task_id or task_ids.")
        ids = [task_id] if task_id else list(task_ids or [])
        if project_id is not None:
            projects = await _guard(todo.list_projects())
            names = {p["id"]: p["name"] for p in projects}
            label = names.get(project_id, project_id)
        else:
            label = "the Inbox"
        if len(ids) == 1:
            await _guard(todo.move_task(ids[0], project_id))
            return f"Task {ids[0]} moved to {label}."
        try:
            await _guard(todo.move_tasks(ids, project_id))
        except ValueError as e:
            raise ToolError(str(e)) from e
        return f"Tasks {', '.join(ids)} moved to {label}."

    @mcp.tool(
        name="task_set_done",
        description="Mark a task done (default) or reopen it with done=false.",
    )
    async def task_set_done(task_id: str, done: bool = True) -> str:
        await _guard(todo.set_done(task_id, done))
        state = "done" if done else "reopened"
        return f"Task {task_id} marked {state}."

    @mcp.tool(
        name="task_delete",
        description=(
            "Move a task to the Trash by id. It can be restored in the "
            "todo app; tasks created outside this token cannot be trashed."
        ),
    )
    async def task_delete(task_id: str) -> str:
        await _guard(todo.trash_task(task_id))
        return f"Task {task_id} moved to the Trash."

    # --- NoteDiscovery tools --------------------------------------------

    @mcp.tool(
        name="folder_list",
        description="List note folders with their note counts. Empty folders are not shown.",
    )
    async def folder_list() -> str:
        folders = await _guard(notediscovery.list_folders())
        if not folders:
            return "No folders found (or the vault is empty)."
        lines = [f"- {f['path']} ({f['note_count']} notes)" for f in folders]
        return "Folders:\n" + "\n".join(lines)

    @mcp.tool(
        name="note_list",
        description="List notes in a folder. Paginated: limit (default 20) and offset.",
    )
    async def note_list(
        folder: str | None = None, limit: int | None = None, offset: int = 0
    ) -> str:
        limit = _validate_limit(
            limit if limit is not None else config.list_default_limit, config
        )
        result = await _guard(
            notediscovery.list_notes(folder=folder, limit=limit, offset=offset)
        )
        notes = result.get("notes", [])
        if not notes:
            return "No notes found."
        lines = [
            f"- {n['path']}" + (f" — {n['title']}" if n.get("title") else "")
            for n in notes
        ]
        total = result.get("total")
        notice = _clip(total, limit) if isinstance(total, int) else ""
        return "Notes:\n" + "\n".join(lines) + notice

    @mcp.tool(
        name="note_create",
        description="Create a note from folder + name (+ content). Optional tags become YAML frontmatter.",
    )
    async def note_create(
        folder: str | None, name: str, content: str, tags: list[str] | None = None
    ) -> str:
        result = await _guard(
            notediscovery.create_note(folder, name, content, tags=tags)
        )
        path = result.get("path", f"{folder}/{name}" if folder else name)
        tag_note = f" ({len(tags)} tags)" if tags else ""
        return f"Created note {path}{tag_note}."

    @mcp.tool(
        name="note_append",
        description="Append content to an existing note (journals, logs). Optional timestamp header.",
    )
    async def note_append(path: str, content: str, add_timestamp: bool = False) -> str:
        await _guard(
            notediscovery.append_note(path, content, add_timestamp=add_timestamp)
        )
        return f"Appended to note {path}."

    @mcp.tool(
        name="note_edit",
        description=(
            "Replace one exact occurrence of old_str in a note with new_str. "
            "old_str must appear exactly once (copy it from note content)."
        ),
    )
    async def note_edit(path: str, old_str: str, new_str: str) -> str:
        result = await _guard(notediscovery.edit_note(path, old_str, new_str))
        return f"Updated note {result.get('path', path)}."

    @mcp.tool(
        name="note_move",
        description="Move or rename a note to a new path.",
    )
    async def note_move(old_path: str, new_path: str) -> str:
        await _guard(notediscovery.move_note(old_path, new_path))
        return f"Moved note {old_path} → {new_path}."

    @mcp.tool(
        name="note_delete",
        description="Permanently delete a note by path. There is no undo.",
    )
    async def note_delete(path: str) -> str:
        await _guard(notediscovery.delete_note(path))
        return f"Deleted note {path}."

    @mcp.tool(
        name="note_get",
        description="Read a note's full markdown content by path. Very long notes are clipped.",
    )
    async def note_get(path: str, offset: int = 0) -> str:
        note = await _guard(notediscovery.get_note(path))
        content = note.get("content", "")
        start = max(offset, 0)
        if start > 0 and start >= len(content):
            return (
                f"Offset {start} is past the end of the note ({len(content):,} chars)."
            )
        window = content[start : start + NOTE_GET_MAX_CHARS]
        if start + len(window) < len(content):
            next_offset = start + NOTE_GET_MAX_CHARS
            total = f"{len(content):,}"
            return (
                window + f"\n\n[...clipped — {total} chars total, showing "
                f"{start}:{next_offset}; pass offset={next_offset} to continue]"
            )
        return window

    @mcp.tool(
        name="note_search",
        description=(
            "Full-text search across note contents. Returns paths with line "
            "numbers and context snippets. Optional: folder filter and pagination."
        ),
    )
    async def note_search(
        query: str,
        folder: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> str:
        limit = _validate_limit(
            limit if limit is not None else config.list_default_limit, config
        )
        result = await _guard(
            notediscovery.search_notes(query, folder=folder, limit=limit, offset=offset)
        )
        results = result.get("results", [])
        if not results:
            return f'No notes matching "{query}".'
        lines = []
        for hit in results:
            for match in hit.get("matches", []):
                context = match.get("context", "")
                context = context.replace(_SEARCH_MARK_OPEN, "").replace(
                    _SEARCH_MARK_CLOSE, ""
                )
                context = re.sub(r"\s+", " ", context).strip()
                lines.append(
                    f"- {hit['path']} L{match.get('line_number', '?')}: {context}"
                )
        header = f'Search "{query}":'
        pagination = result.get("pagination")
        total = pagination.get("total") if isinstance(pagination, dict) else None
        notice = _clip(total, limit) if isinstance(total, int) else ""
        return header + "\n" + "\n".join(lines) + notice

    return mcp
