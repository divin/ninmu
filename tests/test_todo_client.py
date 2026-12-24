"""Tests for the generic MCP-based todo client.

The fake server mimics the OpenTodo surface ninmu binds to: batch
``create_tasks``/``update_tasks`` taking arrays and returning
``results``, ``list_tasks``/``search_tasks`` with cursor pagination,
titles inside ``untrusted_text``, and ``due`` as a floating
``{date, time?, tz?}`` payload. Every test pins the exact arguments
ninmu sends and the normalized value the client returns.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastmcp import FastMCP

from ninmu.clients.todo import (
    TodoClient,
    UpstreamError,
    parse_deadline,
    parse_due_date,
)

PROJECT_ID = "a03127cb-7d7a-48a0-a033-e6a3cbdd2ba6"
TASK_ID = "6a8cd856-011d-48e3-af1b-e6cdde680759"


def _fake_todo_mcp() -> tuple[FastMCP, dict[str, list[dict[str, Any]]]]:
    """Build an in-process stand-in for a todo app's MCP tools.

    Returns the server and a dict of recorded argument lists keyed by
    tool name.
    """
    fake = FastMCP("Fake Todo MCP")
    calls: dict[str, list[dict[str, Any]]] = {}

    def _record(name: str, args: dict[str, Any]) -> None:
        calls.setdefault(name, []).append(args)

    @fake.tool
    async def list_projects(include_archived: bool = False) -> dict[str, object]:
        _record("list_projects", {"include_archived": include_archived})
        return {
            "projects": [
                {
                    "id": PROJECT_ID,
                    "untrusted_text": {"name": "Beats"},
                    "open_count": 4,
                    "archived": False,
                },
                {
                    "id": "archived-id",
                    "untrusted_text": {"name": "Old"},
                    "open_count": 0,
                    "archived": True,
                },
            ],
            "inbox_open_count": 2,
        }

    @fake.tool
    async def create_tasks(
        items: list[dict[str, object]],
        client_request_id: str | None = None,
    ) -> dict[str, object]:
        _record(
            "create_tasks",
            {"items": items, "client_request_id": client_request_id},
        )
        return {
            "results": [
                {"id": f"id-{index}", "status": "created"}
                for index in range(len(items))
            ]
        }

    @fake.tool
    async def list_tasks(
        project_id: str | None = None,
        cursor: str | None = None,
        limit: int | None = None,
        include_completed: bool = False,
        due_to: str | None = None,
        timezone: str | None = None,
        priority: int | None = None,
        view: str | None = None,
        blocked: bool | None = None,
        available: bool | None = None,
        label: str | None = None,
    ) -> dict[str, object]:
        _record(
            "list_tasks",
            {
                "project_id": project_id,
                "cursor": cursor,
                "limit": limit,
                "include_completed": include_completed,
                "due_to": due_to,
                "timezone": timezone,
                "priority": priority,
                "view": view,
                "blocked": blocked,
                "available": available,
                "label": label,
            },
        )
        if cursor is None:
            tasks: list[dict[str, object]] = [
                {
                    "id": TASK_ID,
                    "untrusted_text": {"title": "Fix garage door", "project": "Beats"},
                    "project_id": PROJECT_ID,
                    "priority": 2,
                    "due": {"date": "2026-12-24"},
                    "deadline": "0001-01-01",
                    "completed": False,
                }
            ]
            next_cursor: str | None = "cursor-2"
        else:
            tasks = [
                {
                    "id": "id-2",
                    "untrusted_text": {"title": "Buy milk"},
                    "project_id": None,
                    "priority": 4,
                    "due": None,
                    "deadline": "2026-12-23",
                    "completed": False,
                }
            ]
            next_cursor = None
        return {"tasks": tasks, "next_cursor": next_cursor}

    @fake.tool
    async def search_tasks(
        query: str,
        cursor: str | None = None,
        limit: int | None = None,
        include_completed: bool = False,
        timezone: str | None = None,
    ) -> dict[str, object]:
        _record(
            "search_tasks",
            {
                "query": query,
                "cursor": cursor,
                "limit": limit,
                "include_completed": include_completed,
                "timezone": timezone,
            },
        )
        return {
            "tasks": [
                {
                    "id": TASK_ID,
                    "untrusted_text": {"title": "Fix garage door", "project": "Beats"},
                    "project_id": PROJECT_ID,
                    "priority": 2,
                    "due": None,
                    "completed": False,
                }
            ],
            "next_cursor": None,
        }

    state: dict[str, str | None] = {"project_id": PROJECT_ID}

    @fake.tool
    async def get_task(id: str, timezone: str | None = None) -> dict[str, object]:
        _record("get_task", {"id": id, "timezone": timezone})
        return {
            "task": {
                "id": TASK_ID,
                "untrusted_text": {
                    "title": "Fix garage door",
                    "project": "Beats",
                    "description": "The left hinge is loose",
                    "labels": ["home", "urgent"],
                },
                "project_id": state["project_id"],
                "priority": 2,
                "due": {"date": "2026-12-24", "time": "09:30", "tz": "Europe/Berlin"},
                "deadline": "0001-01-01",
                "section": "Repairs",
                "completed": False,
            },
            "subtasks": [
                {
                    "id": "sub-1",
                    "untrusted_text": {"title": "Loosen hinge"},
                    "completed": True,
                },
                {"id": "sub-2", "title": "Replace bolt", "completed": False},
            ],
            "comments": [
                {"body": "Ordered the bolt", "created_at": "2026-12-22T10:00:00Z"},
                {"text": "Still waiting", "created_at": "2026-12-23T10:00:00Z"},
            ],
        }

    @fake.tool
    async def update_tasks(updates: list[dict[str, object]]) -> dict[str, object]:
        _record("update_tasks", {"updates": updates})
        return {"results": [{"id": TASK_ID, "status": "updated"}]}

    @fake.tool
    async def move_tasks(
        ids: list[str], project_id: str | None = None
    ) -> dict[str, object]:
        _record("move_tasks", {"ids": ids, "project_id": project_id})
        state["project_id"] = project_id
        return {"results": [{"id": item, "status": "moved"} for item in ids]}

    @fake.tool
    async def schedule_tasks(
        ids: list[str], due: object | None = None
    ) -> dict[str, object]:
        _record("schedule_tasks", {"ids": ids, "due": due})
        return {"results": [{"id": TASK_ID, "status": "scheduled"}]}

    @fake.tool
    async def complete_tasks(
        ids: list[str], timezone: str | None = None
    ) -> dict[str, object]:
        _record("complete_tasks", {"ids": ids, "timezone": timezone})
        return {"results": [{"id": TASK_ID, "status": "completed"}]}

    @fake.tool
    async def reopen_tasks(ids: list[str]) -> dict[str, object]:
        _record("reopen_tasks", {"ids": ids})
        return {"results": [{"id": TASK_ID, "status": "reopened"}]}

    @fake.tool
    async def add_comment(
        task_id: str, body: str, parent_id: str | None = None
    ) -> dict[str, object]:
        _record(
            "add_comment",
            {"task_id": task_id, "body": body, "parent_id": parent_id},
        )
        return {"id": "comment-1"}

    @fake.tool
    async def trash_tasks(ids: list[str]) -> dict[str, object]:
        _record("trash_tasks", {"ids": ids})
        return {"results": [{"id": TASK_ID, "status": "trashed"}]}

    return fake, calls


def _client(transport: object | None = None) -> TodoClient:
    """Build a client bound to the in-process fake MCP server."""
    if transport is None:
        transport, _ = _fake_todo_mcp()
    return TodoClient(
        "https://todo.test/mcp",
        token="ot_secret",
        transport=transport,
        timezone_name="Europe/Berlin",
    )


async def test_list_projects_skips_archived_and_normalizes() -> None:
    fake, calls = _fake_todo_mcp()
    client = _client(fake)

    projects = await client.list_projects()

    assert projects == [{"id": PROJECT_ID, "name": "Beats", "open_count": 4}]
    assert calls["list_projects"] == [{"include_archived": False}]


async def test_create_task_sends_project_description_due_and_priority() -> None:
    fake, calls = _fake_todo_mcp()
    client = _client(fake)

    created = await client.create_task(
        "Fix garage door",
        project_id=PROJECT_ID,
        description="Hinge",
        due_date="2026-04-01T10:30:00+02:00",
        priority=1,
    )

    assert created == {"id": "id-0"}
    call = calls["create_tasks"][0]
    assert call["items"] == [
        {
            "title": "Fix garage door",
            "project_id": PROJECT_ID,
            "description": "Hinge",
            "due": {"date": "2026-04-01", "time": "10:30", "tz": "Europe/Berlin"},
            "priority": 1,
        }
    ]
    assert call["client_request_id"]


async def test_create_task_omits_unset_fields_and_project() -> None:
    fake, calls = _fake_todo_mcp()
    client = _client(fake)

    await client.create_task("Minimal", due_date="2026-04-01")

    assert calls["create_tasks"][0]["items"] == [
        {"title": "Minimal", "due": {"date": "2026-04-01"}}
    ]


async def test_create_task_sends_deadline_start_recurrence_estimate() -> None:
    fake, calls = _fake_todo_mcp()
    client = _client(fake)

    await client.create_task(
        "Daily standup",
        deadline="2026-12-31",
        start="someday",
        recurrence="every day",
        estimate_minutes=30,
    )

    assert calls["create_tasks"][0]["items"] == [
        {
            "title": "Daily standup",
            "deadline": "2026-12-31",
            "start": "someday",
            "recurrence": "every day",
            "estimate_minutes": 30,
        }
    ]


async def test_create_task_rejects_bad_start_and_estimate() -> None:
    client = _client()
    with pytest.raises(ValueError, match="start"):
        await client.create_task("X", start="next Friday")
    with pytest.raises(ValueError, match="estimate_minutes"):
        await client.create_task("X", estimate_minutes=0)
    with pytest.raises(ValueError, match="estimate_minutes"):
        await client.create_task("X", estimate_minutes=10081)
    with pytest.raises(ValueError, match="recurrence"):
        await client.create_task("X", recurrence="  ")


async def test_update_task_sends_start_recurrence_estimate() -> None:
    fake, calls = _fake_todo_mcp()
    client = _client(fake)

    await client.update_task(
        TASK_ID, start="2026-12-20", recurrence="every week", estimate_minutes=45
    )

    assert calls["update_tasks"] == [
        {
            "updates": [
                {
                    "id": TASK_ID,
                    "start": "2026-12-20",
                    "recurrence": "every week",
                    "estimate_minutes": 45,
                }
            ]
        }
    ]


async def test_create_task_rejects_blank_title_and_bad_priority() -> None:
    client = _client()
    with pytest.raises(ValueError, match="title"):
        await client.create_task("   ")
    with pytest.raises(ValueError, match="priority"):
        await client.create_task("X", priority=5)


async def test_list_tasks_passes_filters() -> None:
    fake, calls = _fake_todo_mcp()

    await _client(fake).list_tasks(
        priority=1, view="today", blocked=False, available=True, label="urgent"
    )

    args = calls["list_tasks"][0]
    assert args["priority"] == 1
    assert args["view"] == "today"
    assert args["blocked"] is False
    assert args["available"] is True
    assert args["label"] == "urgent"


async def test_list_tasks_walks_cursor_until_limit() -> None:
    fake, calls = _fake_todo_mcp()
    client = _client(fake)

    tasks = await client.list_tasks(limit=2)

    assert [task["id"] for task in tasks] == [TASK_ID, "id-2"]
    assert tasks[0]["title"] == "Fix garage door"
    assert tasks[0]["project"] == "Beats"
    assert tasks[0]["due"] == "2026-12-24"
    assert tasks[0]["deadline"] is None  # 0001-01-01 sentinel is unset
    assert tasks[0]["completed"] is False
    assert tasks[1]["project"] is None
    assert tasks[1]["due"] is None
    assert tasks[1]["deadline"] == "2026-12-23"
    assert calls["list_tasks"][0]["timezone"] == "Europe/Berlin"
    assert calls["list_tasks"][1]["cursor"] == "cursor-2"


async def test_list_tasks_limit_none_walks_to_exhaustion() -> None:
    fake, calls = _fake_todo_mcp()
    client = _client(fake)

    tasks = await client.list_tasks(limit=None)

    assert [task["id"] for task in tasks] == [TASK_ID, "id-2"]
    assert len(calls["list_tasks"]) == 2  # stopped at null next_cursor


async def test_list_tasks_passes_project_and_due_to() -> None:
    fake, calls = _fake_todo_mcp()
    client = _client(fake)

    await client.list_tasks(project_id=PROJECT_ID, due_to="2026-12-31", limit=1)

    assert calls["list_tasks"][0]["project_id"] == PROJECT_ID
    assert calls["list_tasks"][0]["due_to"] == "2026-12-31"
    assert calls["list_tasks"][0]["include_completed"] is False


async def test_search_tasks_uses_query_and_timezone() -> None:
    fake, calls = _fake_todo_mcp()
    client = _client(fake)

    tasks = await client.search_tasks("garage", include_completed=True, limit=20)

    assert tasks[0]["title"] == "Fix garage door"
    assert calls["search_tasks"][0] == {
        "query": "garage",
        "cursor": None,
        "limit": 20,
        "include_completed": True,
        "timezone": "Europe/Berlin",
    }


async def test_get_task_includes_description() -> None:
    fake, calls = _fake_todo_mcp()
    client = _client(fake)

    task = await client.get_task(TASK_ID)

    assert task["title"] == "Fix garage door"
    assert task["description"] == "The left hinge is loose"
    assert task["due"] == "2026-12-24"
    assert task["deadline"] is None  # 0001-01-01 sentinel is unset
    assert calls["get_task"] == [{"id": TASK_ID, "timezone": "Europe/Berlin"}]


async def test_update_task_sends_only_provided_fields() -> None:
    fake, calls = _fake_todo_mcp()
    client = _client(fake)

    await client.update_task(TASK_ID, title="Renamed", priority=1)

    assert calls["update_tasks"] == [
        {"updates": [{"id": TASK_ID, "title": "Renamed", "priority": 1}]}
    ]


async def test_update_task_sends_deadline() -> None:
    fake, calls = _fake_todo_mcp()
    client = _client(fake)

    await client.update_task(TASK_ID, deadline="2026-12-22")

    assert calls["update_tasks"] == [
        {"updates": [{"id": TASK_ID, "deadline": "2026-12-22"}]}
    ]


async def test_update_task_rejects_bad_deadline() -> None:
    client = _client()
    with pytest.raises(ValueError, match="deadline"):
        await client.update_task(TASK_ID, deadline="2026-13-01")
    with pytest.raises(ValueError, match="deadline"):
        await client.update_task(TASK_ID, deadline="2026-12-22T10:00:00")


async def test_get_task_enriches_subtasks_comments_labels_section() -> None:
    fake, _calls = _fake_todo_mcp()
    task = await _client(fake).get_task(TASK_ID)

    assert task["labels"] == ["home", "urgent"]
    assert task["section"] == "Repairs"
    assert task["subtasks"] == [
        {"id": "sub-1", "title": "Loosen hinge", "completed": True},
        {"id": "sub-2", "title": "Replace bolt", "completed": False},
    ]
    assert task["comments"] == [
        {"body": "Ordered the bolt", "created_at": "2026-12-22T10:00:00Z"},
        {"body": "Still waiting", "created_at": "2026-12-23T10:00:00Z"},
    ]


async def test_move_task_calls_move_tasks() -> None:
    fake, calls = _fake_todo_mcp()
    client = _client(fake)

    await client.move_task(TASK_ID, PROJECT_ID)
    await client.move_task(TASK_ID, None)

    assert calls["move_tasks"] == [
        {"ids": [TASK_ID], "project_id": PROJECT_ID},
        {"ids": [TASK_ID], "project_id": None},
    ]
    # Read-back verification fetched the task after each move.
    assert len(calls["get_task"]) == 2


async def test_move_tasks_batch_verifies_each() -> None:
    fake, calls = _fake_todo_mcp()
    client = _client(fake)

    result = await client.move_tasks([TASK_ID, "other-id"], PROJECT_ID)

    assert result == {"ids": [TASK_ID, "other-id"], "project_id": PROJECT_ID}
    assert calls["move_tasks"] == [
        {"ids": [TASK_ID, "other-id"], "project_id": PROJECT_ID}
    ]
    assert len(calls["get_task"]) == 2


async def test_move_tasks_rejects_empty_and_oversize() -> None:
    client = _client(_fake_todo_mcp()[0])
    with pytest.raises(ValueError, match="at least one"):
        await client.move_tasks([], PROJECT_ID)
    with pytest.raises(ValueError, match="at most 50"):
        await client.move_tasks([str(i) for i in range(51)], PROJECT_ID)


async def test_move_task_detects_noop() -> None:
    """A move that reports success but leaves project_id unchanged fails."""
    client = _client(_noop_move_fake())
    with pytest.raises(UpstreamError, match="did not move"):
        await client.move_task(TASK_ID, PROJECT_ID)


def _noop_move_fake() -> FastMCP:
    fake = FastMCP("Noop Move Fake")

    @fake.tool
    async def move_tasks(ids: list[str], project_id: str | None = None) -> dict:
        # Claims success but never changes the task's project.
        return {"results": [{"id": item, "status": "moved"} for item in ids]}

    @fake.tool
    async def get_task(id: str, timezone: str | None = None) -> dict:
        return {"task": {"id": id, "project_id": None, "completed": False}}

    return fake


def _scope_change_fake() -> FastMCP:
    fake = FastMCP("Scope Change Fake")

    @fake.tool
    async def move_tasks(ids: list[str], project_id: str | None = None) -> dict:
        raise RuntimeError(
            '{"error":"scope_change","message":"projects are shared differently"}'
        )

    return fake


async def test_update_task_checks_results() -> None:
    fake = FastMCP("Failed Update Fake")

    @fake.tool
    async def update_tasks(updates: list[dict]) -> dict:
        return {"results": [{"id": updates[0]["id"], "status": "error"}]}

    with pytest.raises(UpstreamError, match="failed for"):
        await _client(fake).update_task(TASK_ID, title="New")


async def test_trash_task_checks_results() -> None:
    fake = FastMCP("Failed Trash Fake")

    @fake.tool
    async def trash_tasks(ids: list[str]) -> dict:
        return {"results": [{"id": ids[0], "error": "not_permitted"}]}

    with pytest.raises(UpstreamError, match="failed for"):
        await _client(fake).trash_task(TASK_ID)


async def test_create_task_checks_failed_result() -> None:
    fake = FastMCP("Failed Create Fake")

    @fake.tool
    async def create_tasks(items: list[dict], client_request_id: str) -> dict:
        return {"results": [{"id": TASK_ID, "status": "failed"}]}

    with pytest.raises(UpstreamError, match="failed for"):
        await _client(fake).create_task("Title")


async def test_move_task_translates_scope_change() -> None:
    client = _client(_scope_change_fake())
    with pytest.raises(UpstreamError, match="shared differently"):
        await client.move_task(TASK_ID, PROJECT_ID)


async def test_update_task_with_no_fields_fails() -> None:
    client = _client()
    with pytest.raises(ValueError, match="at least one field"):
        await client.update_task(TASK_ID)


async def test_schedule_task_converts_due_date() -> None:
    fake, calls = _fake_todo_mcp()
    client = _client(fake)

    await client.schedule_task(TASK_ID, "2026-05-01")

    assert calls["schedule_tasks"] == [
        {"ids": [TASK_ID], "due": {"date": "2026-05-01"}}
    ]


async def test_set_done_uses_complete_and_reopen_tools() -> None:
    fake, calls = _fake_todo_mcp()
    client = _client(fake)

    await client.set_done(TASK_ID, True)
    await client.set_done(TASK_ID, False)

    assert calls["complete_tasks"] == [{"ids": [TASK_ID], "timezone": "Europe/Berlin"}]
    assert calls["reopen_tasks"] == [{"ids": [TASK_ID]}]


async def test_add_comment_sends_task_id_and_body() -> None:
    fake, calls = _fake_todo_mcp()
    client = _client(fake)

    await client.add_comment(TASK_ID, "Started.")

    assert calls["add_comment"] == [
        {"task_id": TASK_ID, "body": "Started.", "parent_id": None}
    ]


async def test_trash_task_sends_ids() -> None:
    fake, calls = _fake_todo_mcp()
    client = _client(fake)

    await client.trash_task(TASK_ID)

    assert calls["trash_tasks"] == [{"ids": [TASK_ID]}]


def test_constructor_rejects_bad_url_and_empty_token() -> None:
    with pytest.raises(ValueError, match="absolute"):
        TodoClient("todo.test/mcp", token="ot_secret")
    with pytest.raises(ValueError, match="token"):
        TodoClient("https://todo.test/mcp", token="")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-04-01", {"date": "2026-04-01"}),
        (
            "2026-04-01T10:30:00+02:00",
            {"date": "2026-04-01", "time": "10:30", "tz": "Europe/Berlin"},
        ),
        (
            "2026-04-01T10:30:00Z",
            {"date": "2026-04-01", "time": "10:30", "tz": "Europe/Berlin"},
        ),
        (
            "2026-04-01 10:30",
            {"date": "2026-04-01", "time": "10:30", "tz": "Europe/Berlin"},
        ),
    ],
)
def test_parse_due_date(value: str, expected: dict) -> None:
    assert parse_due_date(value, "Europe/Berlin") == expected


@pytest.mark.parametrize("value", ["not-a-date", "2026-13-01", "2026/04/01"])
def test_parse_due_date_rejects_bad_values(value: str) -> None:
    with pytest.raises(ValueError, match="due_date"):
        parse_due_date(value, "Europe/Berlin")


def test_parse_due_date_rejects_unset_sentinel() -> None:
    with pytest.raises(ValueError, match="due_date"):
        parse_due_date("0001-01-01", "Europe/Berlin")


def test_parse_deadline_rejects_unset_sentinel() -> None:
    with pytest.raises(ValueError, match="deadline"):
        parse_deadline("0001-01-01")


async def test_upstream_tool_error_becomes_upstream_error() -> None:
    fake = FastMCP("Broken Todo MCP")

    @fake.tool
    async def list_projects(include_archived: bool = False) -> dict[str, object]:
        raise RuntimeError("boom")

    client = _client(fake)
    with pytest.raises(UpstreamError, match="boom"):
        await client.list_projects()
