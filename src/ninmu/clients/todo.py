"""Generic MCP-based todo client.

Connects to a todo app's streamable-HTTP MCP server using a Bearer API
token and exposes only the task operations ninmu needs. Nothing in this
module is tied to a particular todo app: the endpoint, token, and
due-date timezone come from configuration, and the tool names
(``create_tasks``, ``list_tasks``, ...) are the only app-specific
surface. Batch writes return ``results``; task titles live in
``untrusted_text``; listing paginates by cursor. The client normalizes
upstream payloads into plain dicts the server formats terse.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import date, datetime
from typing import Any
from urllib.parse import urlsplit

from pydantic_ai.mcp import FastMCPClient, MCPToolset

JsonResponse = dict[str, Any] | list[Any]

_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME = re.compile(
    r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?"
    r"(?:[Zz]|[+-]\d{2}:?\d{2})?$"
)


class UpstreamError(Exception):
    """A todo MCP tool call failed."""


class TodoClient:
    """Call a todo app's MCP task tools and normalize the results.

    Parameters
    ----------
    mcp_url : str
        Absolute URL of the todo app's streamable-HTTP MCP endpoint, for
        example ``http://host.docker.internal:9018/mcp``.
    token : str
        Bearer API token (``ot_`` prefix in OpenTodo) with permission to
        read and write tasks.
    timezone_name : str, optional
        IANA time zone used to interpret wall-clock times in due dates
        and to scope listings. Defaults to ``"UTC"``.
    transport : object or None, optional
        Internal override with the same interface as ``FastMCPClient``
        (for example an in-process FastMCP server) used by tests.
    timeout : float, optional
        Per-request timeout in seconds.

    Raises
    ------
    ValueError
        If the MCP URL or token is invalid.
    """

    # Upstream caps a single list page at 200; ask for the page we need
    # but never more than that.
    _MAX_PAGE_SIZE = 200

    def __init__(
        self,
        mcp_url: str,
        *,
        token: str,
        timezone_name: str = "UTC",
        transport: Any | None = None,
        timeout: float = 30.0,
    ) -> None:
        parsed = urlsplit(mcp_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("Todo MCP URL must be an absolute HTTP(S) URL")
        if parsed.query or parsed.fragment:
            raise ValueError("Todo MCP URL must not include a query or fragment")
        if not token:
            raise ValueError("Todo API token must not be empty")

        self._timezone_name = timezone_name
        if transport is None:
            self._client = FastMCPClient(str(mcp_url), auth=token, timeout=timeout)
        else:
            self._client = FastMCPClient(transport, timeout=timeout)
        self._toolset = MCPToolset(self._client, tool_error_behavior="error")

    async def list_projects(self) -> list[dict[str, Any]]:
        """List non-archived projects with open counts.

        Returns
        -------
        list of dict
            Projects with ``id`` (UUID string), ``name``, and
            ``open_count``.
        """
        payload = await self._call("list_projects", {"include_archived": False})
        projects = payload.get("projects", []) if isinstance(payload, dict) else []
        return [
            {
                "id": project["id"],
                "name": _untrusted_text(project).get("name") or "(untitled)",
                "open_count": project.get("open_count", 0),
            }
            for project in projects
            if isinstance(project, dict) and not project.get("archived")
        ]

    async def create_task(
        self,
        title: str,
        *,
        project_id: str | None = None,
        description: str | None = None,
        due_date: str | None = None,
        priority: int | None = None,
        deadline: str | None = None,
        start: str | None = None,
        recurrence: str | None = None,
        estimate_minutes: int | None = None,
    ) -> dict[str, Any]:
        """Create a task; omitting ``project_id`` lands it in the Inbox.

        Parameters
        ----------
        title : str
            Task title. Must be non-empty after stripping whitespace.
        project_id : str or None, optional
            Project id (UUID string). ``None`` creates a projectless
            task, which is the Inbox.
        description : str or None, optional
            Optional task description (Markdown).
        due_date : str or None, optional
            Optional due date as an ISO 8601 date or datetime.
        priority : int or None, optional
            Priority 1 (highest) to 4 (default).

        Returns
        -------
        dict
            The created task, at least ``id``.
        """
        title = (title or "").strip()
        if not title:
            raise ValueError("Task title must not be empty")
        if priority is not None and not 1 <= priority <= 4:
            raise ValueError("priority must be between 1 (highest) and 4 (default)")
        item: dict[str, Any] = {"title": title}
        if project_id is not None:
            item["project_id"] = project_id
        if description is not None:
            item["description"] = description
        if due_date is not None:
            item["due"] = parse_due_date(due_date, self._timezone_name)
        if priority is not None:
            item["priority"] = priority
        if deadline is not None:
            item["deadline"] = parse_deadline(deadline)
        if start is not None:
            item["start"] = parse_start(start)
        if recurrence is not None:
            item["recurrence"] = parse_recurrence(recurrence)
        if estimate_minutes is not None:
            item["estimate_minutes"] = parse_estimate_minutes(estimate_minutes)
        payload = await self._call(
            "create_tasks",
            {"items": [item], "client_request_id": uuid.uuid4().hex},
        )
        results = _check_results(payload, "create_tasks")
        return {"id": results[0]["id"]}

    async def list_tasks(
        self,
        *,
        project_id: str | None = None,
        include_completed: bool = False,
        limit: int | None = 100,
        due_to: str | None = None,
        priority: int | None = None,
        view: str | None = None,
        blocked: bool | None = None,
        available: bool | None = None,
        label: str | None = None,
    ) -> list[dict[str, Any]]:
        """List tasks, walking cursor pages until ``limit`` or the end.

        Parameters
        ----------
        project_id : str or None, optional
            Restrict to one project; ``None`` lists all projects.
        include_completed : bool, optional
            Also return completed tasks.
        limit : int or None, optional
            Maximum number of tasks to return. ``None`` walks every
            cursor page until the upstream list is exhausted.
        due_to : str or None, optional
            Only tasks due on or before this ``YYYY-MM-DD`` date.
        """
        args: dict[str, Any] = {
            "timezone": self._timezone_name,
            "include_completed": include_completed,
        }
        if project_id is not None:
            args["project_id"] = project_id
        if due_to is not None:
            args["due_to"] = due_to
        if priority is not None:
            if not 1 <= priority <= 4:
                raise ValueError("priority must be between 1 (highest) and 4 (default)")
            args["priority"] = priority
        if view is not None:
            args["view"] = view
        if blocked is not None:
            args["blocked"] = blocked
        if available is not None:
            args["available"] = available
        if label is not None:
            args["label"] = label
        return await self._walk_pages("list_tasks", args, limit)

    async def search_tasks(
        self,
        query: str,
        *,
        include_completed: bool = False,
        limit: int | None = 100,
    ) -> list[dict[str, Any]]:
        """Search tasks across all projects by title or description text.

        ``limit=None`` walks every cursor page until the search is
        exhausted, mirroring :meth:`list_tasks`.
        """
        args: dict[str, Any] = {
            "query": query,
            "timezone": self._timezone_name,
            "include_completed": include_completed,
        }
        return await self._walk_pages("search_tasks", args, limit)

    async def get_task(self, task_id: str) -> dict[str, Any]:
        """Fetch one task, including description, subtasks and comments.

        Upstream returns the task under ``task`` with ``subtasks`` and
        ``comments`` as siblings; both are normalized onto the result.
        """
        payload = await self._call(
            "get_task", {"id": task_id, "timezone": self._timezone_name}
        )
        subtasks: list[dict[str, Any]] = []
        comments: list[dict[str, Any]] = []
        if isinstance(payload, dict) and isinstance(payload.get("task"), dict):
            subtasks = _normalize_subtasks(payload.get("subtasks"))
            comments = _normalize_comments(payload.get("comments"))
            payload = payload["task"]
        normalized = _normalize_task(payload, include_description=True)
        normalized["subtasks"] = subtasks
        normalized["comments"] = comments
        return normalized

    async def update_task(
        self,
        task_id: str,
        *,
        title: str | None = None,
        description: str | None = None,
        priority: int | None = None,
        deadline: str | None = None,
        start: str | None = None,
        recurrence: str | None = None,
        estimate_minutes: int | None = None,
    ) -> dict[str, Any]:
        """Update a task's title, description, priority, or deadline.

        Only provided fields change. Due dates are not updated here;
        use :meth:`schedule_task`. The ``deadline`` is a date-only
        must-be-done-by date, distinct from the do-on due date.
        Raises ``ValueError`` when no field is provided or the
        deadline is not a valid ``YYYY-MM-DD`` date.
        """
        update: dict[str, Any] = {"id": task_id}
        if title is not None:
            update["title"] = title
        if description is not None:
            update["description"] = description
        if priority is not None:
            if not 1 <= priority <= 4:
                raise ValueError("priority must be between 1 (highest) and 4 (default)")
            update["priority"] = priority
        if deadline is not None:
            update["deadline"] = parse_deadline(deadline)
        if start is not None:
            update["start"] = parse_start(start)
        if recurrence is not None:
            update["recurrence"] = parse_recurrence(recurrence)
        if estimate_minutes is not None:
            update["estimate_minutes"] = parse_estimate_minutes(estimate_minutes)
        if len(update) == 1:
            raise ValueError("update_task requires at least one field to change")
        payload = await self._call("update_tasks", {"updates": [update]})
        _check_results(payload, "update_tasks")
        return {"id": task_id}

    async def move_task(self, task_id: str, project_id: str | None) -> dict[str, Any]:
        """Move one task to another project, or the Inbox when ``None``.

        Verifies the move by re-fetching the task and checking its
        ``project_id`` actually changed; a success response that left
        the task in place raises ``UpstreamError``.
        """
        await self.move_tasks([task_id], project_id)
        return {"id": task_id, "project_id": project_id}

    async def move_tasks(
        self, task_ids: list[str], project_id: str | None
    ) -> dict[str, Any]:
        """Move up to 50 tasks to another project (or Inbox when ``None``).

        Checks per-item results and re-fetches every task to verify
        its ``project_id`` matches the target.
        """
        if not task_ids:
            raise ValueError("move_tasks requires at least one task id")
        if len(task_ids) > 50:
            raise ValueError("move_tasks accepts at most 50 task ids")
        payload = await self._call(
            "move_tasks", {"ids": task_ids, "project_id": project_id}
        )
        _check_results(payload, "move_tasks")
        for task_id in task_ids:
            fetched = await self.get_task(task_id)
            if fetched.get("project_id") != project_id:
                raise UpstreamError(
                    f"Todo move_tasks reported success but task {task_id} "
                    f"did not move to project {project_id!r} "
                    f"(still in {fetched.get('project_id')!r})"
                )
        return {"ids": task_ids, "project_id": project_id}

    async def schedule_task(self, task_id: str, due_date: str) -> dict[str, Any]:
        """Set a task's due date from an ISO 8601 date or datetime."""
        payload = await self._call(
            "schedule_tasks",
            {"ids": [task_id], "due": parse_due_date(due_date, self._timezone_name)},
        )
        _check_results(payload, "schedule_tasks")
        return {"id": task_id}

    async def set_done(self, task_id: str, done: bool) -> dict[str, Any]:
        """Mark a task completed, or reopen it when ``done`` is false."""
        if done:
            payload = await self._call(
                "complete_tasks", {"ids": [task_id], "timezone": self._timezone_name}
            )
            _check_results(payload, "complete_tasks")
        else:
            payload = await self._call("reopen_tasks", {"ids": [task_id]})
            _check_results(payload, "reopen_tasks")
        return {"id": task_id, "done": done}

    async def add_comment(self, task_id: str, comment: str) -> dict[str, Any]:
        """Add a comment to a task."""
        await self._call("add_comment", {"task_id": task_id, "body": comment})
        return {"id": task_id}

    async def trash_task(self, task_id: str) -> dict[str, Any]:
        """Move a task to the Trash (restorable in the todo app)."""
        payload = await self._call("trash_tasks", {"ids": [task_id]})
        _check_results(payload, "trash_tasks")
        return {"id": task_id}

    async def _walk_pages(
        self, tool_name: str, args: dict[str, Any], limit: int | None
    ) -> list[dict[str, Any]]:
        """Call a paged listing tool, following ``next_cursor`` to ``limit``.

        ``limit=None`` walks until ``next_cursor`` is null, returning
        every result the upstream has.
        """
        tasks: list[dict[str, Any]] = []
        cursor: str | None = None
        while limit is None or len(tasks) < limit:
            page_limit = (
                self._MAX_PAGE_SIZE
                if limit is None
                else min(limit - len(tasks), self._MAX_PAGE_SIZE)
            )
            page_args = {**args, "limit": page_limit}
            if cursor is not None:
                page_args["cursor"] = cursor
            payload = await self._call(tool_name, page_args)
            if not isinstance(payload, dict):
                raise UpstreamError(f"Todo {tool_name} returned a non-object payload")
            for raw_task in payload.get("tasks", []):
                if isinstance(raw_task, dict):
                    tasks.append(_normalize_task(raw_task))
            cursor = payload.get("next_cursor")
            if not cursor:
                break
        return tasks

    async def _call(self, tool_name: str, args: dict[str, Any]) -> JsonResponse:
        """Invoke one upstream tool, wrapping failures in ``UpstreamError``."""
        try:
            result = await self._toolset.direct_call_tool(tool_name, args)
            payload = _mcp_json(result)
            if isinstance(payload, dict) and payload.get("error"):
                raise UpstreamError(_translate_upstream_error(payload))
            return payload
        except UpstreamError:
            raise
        except Exception as exc:
            raise UpstreamError(_translate_exception(tool_name, exc)) from exc


def _translate_upstream_error(payload: dict[str, Any]) -> str:
    """Turn an upstream ``{"error", "message"}`` payload into a message."""
    code = payload.get("error")
    message = payload.get("message") or ""
    if code == "scope_change":
        return (
            "upstream refused the move: the projects are shared differently; "
            "move the task in the app UI instead"
        )
    if code == "not_permitted":
        return (
            "upstream refused the operation: not permitted for this token "
            "(e.g. a task created with a different token); do it in the app UI"
        )
    return message or f"upstream error: {code}"


def _translate_exception(tool_name: str, exc: Exception) -> str:
    """Translate a client-side exception, recognising upstream error codes."""
    text = str(exc)
    for code, detail in (
        ('"error":"scope_change"', "scope_change"),
        ('"error": "scope_change"', "scope_change"),
        ("scope_change", "scope_change"),
    ):
        if code in text:
            return (
                "upstream refused the move: the projects are shared differently; "
                "move the task in the app UI instead"
            )
    if "not_permitted" in text:
        return (
            "upstream refused the operation: not permitted for this token "
            "(e.g. a task created with a different token); do it in the app UI"
        )
    return f"Todo {tool_name} failed: {exc}"


# Per-item result statuses that mean the item was not applied.
_FAILURE_STATUSES = {
    "error",
    "failed",
    "not_found",
    "not_permitted",
    "scope_change",
    "conflict",
    "refused",
    "skipped",
}


def _check_results(payload: Any, tool_name: str) -> list[dict[str, Any]]:
    """Verify a batch write's ``results``; raise naming failed ids.

    Raises
    ------
    UpstreamError
        When the payload has no results, a top-level error, or any
        item with an ``error`` field or a failure status.
    """
    if isinstance(payload, dict) and payload.get("error"):
        raise UpstreamError(_translate_upstream_error(payload))
    results = payload.get("results", []) if isinstance(payload, dict) else []
    if not results:
        raise UpstreamError(f"Todo {tool_name} returned no results")
    failed: list[str] = []
    for result in results:
        if not isinstance(result, dict):
            failed.append("(unknown)")
            continue
        status = str(result.get("status", "")).lower()
        if result.get("error") or status in _FAILURE_STATUSES:
            failed.append(str(result.get("id", "(unknown)")))
    if failed:
        raise UpstreamError(f"Todo {tool_name} failed for: {', '.join(failed)}")
    return results


def parse_deadline(value: str) -> str:
    """Validate a date-only ``YYYY-MM-DD`` deadline, returning it unchanged.

    Raises
    ------
    ValueError
        If ``value`` is not a valid calendar date.
    """
    candidate = value.strip()
    try:
        date.fromisoformat(candidate)
    except ValueError as exc:
        raise ValueError("deadline must be an ISO 8601 date (YYYY-MM-DD)") from exc
    if candidate == _UNSET_DATE:
        raise ValueError("deadline must be an ISO 8601 date (YYYY-MM-DD)")
    return candidate


def parse_start(value: str) -> str:
    """Validate a task start: a ``YYYY-MM-DD`` date or ``"someday"``."""
    candidate = value.strip()
    if candidate == "someday":
        return candidate
    try:
        date.fromisoformat(candidate)
    except ValueError as exc:
        raise ValueError(
            'start must be an ISO 8601 date (YYYY-MM-DD) or "someday"'
        ) from exc
    if candidate == _UNSET_DATE:
        raise ValueError('start must be an ISO 8601 date (YYYY-MM-DD) or "someday"')
    return candidate


def parse_recurrence(value: str) -> str:
    """Validate a recurrence string (free text, e.g. ``"every day"``)."""
    candidate = value.strip()
    if not candidate:
        raise ValueError("recurrence must not be empty")
    return candidate


def parse_estimate_minutes(value: int) -> int:
    """Validate an estimate in whole minutes, 1 to 10080 (one week)."""
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 10080:
        raise ValueError("estimate_minutes must be an integer between 1 and 10080")
    return value


def parse_due_date(value: str, timezone_name: str) -> dict[str, Any]:
    """Validate and normalize an ISO 8601 due date to a floating due payload.

    Date-only values become ``{"date": ...}``. Datetimes become
    ``{"date": ..., "time": "HH:MM", "tz": timezone_name}``: the
    wall-clock time is preserved and pinned to the configured IANA
    zone, so any numeric offset in the input is superseded by it.

    Raises
    ------
    ValueError
        If ``value`` is not a supported ISO 8601 date or datetime.
    """
    candidate = value.strip()
    if candidate == _UNSET_DATE:
        raise ValueError("due_date must be an ISO 8601 date (YYYY-MM-DD) or datetime")
    if _DATE_ONLY.fullmatch(candidate):
        try:
            date.fromisoformat(candidate)
        except ValueError as exc:
            raise ValueError(
                "due_date must be an ISO 8601 date (YYYY-MM-DD) or datetime"
            ) from exc
        return {"date": candidate}
    if _DATETIME.fullmatch(candidate):
        try:
            parsed = datetime.fromisoformat(
                candidate.replace("Z", "+00:00").replace("z", "+00:00")
            )
        except ValueError as exc:
            raise ValueError(
                "due_date must be an ISO 8601 date (YYYY-MM-DD) or datetime"
            ) from exc
        return {
            "date": parsed.date().isoformat(),
            "time": parsed.strftime("%H:%M"),
            "tz": timezone_name,
        }
    raise ValueError("due_date must be an ISO 8601 date (YYYY-MM-DD) or datetime")


def _untrusted_text(payload: dict[str, Any]) -> dict[str, Any]:
    """Return the ``untrusted_text`` sub-object, or an empty dict."""
    text = payload.get("untrusted_text")
    return text if isinstance(text, dict) else {}


# Upstream zero-date sentinel for an unset date; treat as absent.
_UNSET_DATE = "0001-01-01"


def _due_date_string(due: Any) -> str | None:
    """Extract the ``YYYY-MM-DD`` date from a floating due payload."""
    if isinstance(due, dict):
        value = due.get("date")
    elif isinstance(due, str):
        value = due[:10]
    else:
        return None
    return None if value == _UNSET_DATE else value


def _deadline_string(deadline: Any) -> str | None:
    """Return a deadline ``YYYY-MM-DD`` string, or ``None`` when unset."""
    if not isinstance(deadline, str) or not deadline:
        return None
    value = deadline[:10]
    return None if value == _UNSET_DATE else value


def _label_names(*sources: Any) -> list[str]:
    """Collect label names from the first non-empty source."""
    for source in sources:
        if isinstance(source, list):
            names = [
                item.get("name") if isinstance(item, dict) else item for item in source
            ]
            names = [str(name) for name in names if name]
            if names:
                return names
    return []


def _section_name(section: Any) -> str | None:
    """Return a section name from a string or ``{"name": ...}`` payload."""
    if isinstance(section, str) and section:
        return section
    if isinstance(section, dict):
        name = section.get("name")
        if isinstance(name, str) and name:
            return name
    return None


def _normalize_subtasks(raw: Any) -> list[dict[str, Any]]:
    """Flatten subtasks to id/title/completed."""
    if not isinstance(raw, list):
        return []
    subtasks = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        text = _untrusted_text(item)
        subtasks.append(
            {
                "id": item.get("id"),
                "title": text.get("title") or item.get("title") or "(untitled)",
                "completed": bool(item.get("completed")),
            }
        )
    return subtasks


def _normalize_comments(raw: Any) -> list[dict[str, Any]]:
    """Flatten comments to body/created_at, dropping body-less entries."""
    if not isinstance(raw, list):
        return []
    comments = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        body = item.get("body") or item.get("text") or ""
        if not isinstance(body, str) or not body:
            continue
        entry: dict[str, Any] = {"body": body}
        if item.get("created_at"):
            entry["created_at"] = item["created_at"]
        comments.append(entry)
    return comments


def _start_string(start: Any) -> str | None:
    """Return a task start date (or ``"someday"``), or ``None`` when unset."""
    if not isinstance(start, str) or not start:
        return None
    return None if start == _UNSET_DATE else start


def _normalize_task(
    payload: Any, *, include_description: bool = False
) -> dict[str, Any]:
    """Flatten an upstream task payload into the dict ninmu formats."""
    if not isinstance(payload, dict):
        raise UpstreamError("Todo task payload is not an object")
    text = _untrusted_text(payload)
    normalized: dict[str, Any] = {
        "id": payload.get("id"),
        "title": text.get("title") or payload.get("title") or "(untitled)",
        "project": text.get("project") or None,
        "project_id": payload.get("project_id"),
        "priority": payload.get("priority"),
        "due": _due_date_string(payload.get("due")),
        "deadline": _deadline_string(payload.get("deadline")),
        "start": _start_string(payload.get("start")),
        "recurrence": payload.get("recurrence") or None,
        "estimate_minutes": (
            int(payload["estimate_minutes"])
            if isinstance(payload.get("estimate_minutes"), (int, float))
            else None
        ),
        "completed": bool(payload.get("completed")),
    }
    normalized["labels"] = _label_names(text.get("labels"), payload.get("labels"))
    normalized["section"] = _section_name(payload.get("section"))
    if include_description:
        normalized["description"] = text.get("description") or payload.get(
            "description"
        )
    return normalized


def _mcp_json(result: Any) -> JsonResponse:
    """Coerce an MCP tool result into a JSON response object.

    FastMCP's MCP client returns typed results as a dict and catalog-style
    results as a JSON string; older client versions may expose the same data
    on ``CallToolResult`` attributes.
    """
    if isinstance(result, (dict, list)):
        return result
    if isinstance(result, str):
        payload = json.loads(result)
        if not isinstance(payload, (dict, list)):
            raise TypeError("Todo MCP tool returned a non-JSON value")
        return payload
    for attribute in ("data", "structured_content"):
        value = getattr(result, attribute, None)
        if isinstance(value, (dict, list)):
            return value
    text = getattr(result, "text", None)
    if isinstance(text, str):
        return _mcp_json(text)
    raise TypeError("Todo MCP tool returned an unexpected result shape")
