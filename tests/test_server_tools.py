"""Tests for the MCP tool layer.

Tool functions run against in-memory fake clients, so tests exercise
formatting and validation without touching any upstream service.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from ninmu.clients.notediscovery import UpstreamError as NoteUpstreamError
from ninmu.config import Config
from ninmu.server import build_server


async def _call(client, tool_name, **kwargs):
    """Call a tool and return the raw result (note tests read content[0])."""
    return await client.call_tool(tool_name, kwargs)


"""Task-tool tests against a fake TodoClient returning normalized dicts."""

PROJECT_ID = "a03127cb-7d7a-48a0-a033-e6a3cbdd2ba6"
TASK_ID = "6a8cd856-011d-48e3-af1b-e6cdde680759"


class FakeTodo:
    """Records calls and returns normalized task dicts."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    async def list_projects(self):
        self.calls.append(("list_projects",))
        return [
            {"id": PROJECT_ID, "name": "Beats", "open_count": 4},
            {"id": "proj-2", "name": "Work", "open_count": 1},
        ]

    async def create_task(
        self,
        title,
        *,
        project_id=None,
        description=None,
        due_date=None,
        priority=None,
        deadline=None,
        start=None,
        recurrence=None,
        estimate_minutes=None,
    ):
        self.calls.append(
            (
                "create_task",
                title,
                project_id,
                description,
                due_date,
                priority,
                deadline,
                start,
                recurrence,
                estimate_minutes,
            )
        )
        return {"id": "created-id"}

    async def list_tasks(
        self,
        *,
        project_id=None,
        include_completed=False,
        limit=100,
        due_to=None,
        priority=None,
        view=None,
        blocked=None,
        available=None,
        label=None,
    ):
        self.calls.append(
            (
                "list_tasks",
                project_id,
                include_completed,
                limit,
                due_to,
                priority,
                view,
                blocked,
                available,
                label,
            )
        )
        return [
            {
                "id": TASK_ID,
                "title": "Fix garage door",
                "project": "Beats",
                "project_id": PROJECT_ID,
                "priority": 2,
                "due": "2026-12-24",
                "deadline": "2026-12-22",
                "completed": False,
            },
            {
                "id": "id-2",
                "title": "Buy milk",
                "project": None,
                "project_id": None,
                "priority": 4,
                "due": None,
                "completed": False,
            },
        ]

    async def search_tasks(self, query, *, include_completed=False, limit=100):
        self.calls.append(("search_tasks", query, include_completed, limit))
        return [
            {
                "id": TASK_ID,
                "title": "Fix garage door",
                "project": "Beats",
                "project_id": PROJECT_ID,
                "priority": 2,
                "due": None,
                "completed": False,
            },
            {
                "id": "id-2",
                "title": "Buy milk",
                "project": None,
                "project_id": None,
                "priority": 4,
                "due": None,
                "completed": True,
            },
        ]

    async def get_task(self, task_id):
        self.calls.append(("get_task", task_id))
        return {
            "id": TASK_ID,
            "title": "Fix garage door",
            "project": "Beats",
            "project_id": PROJECT_ID,
            "priority": 2,
            "due": "2026-12-24",
            "deadline": "2026-12-22",
            "start": "2026-12-20",
            "recurrence": "every week",
            "estimate_minutes": 45,
            "labels": ["home", "urgent"],
            "section": "Repairs",
            "subtasks": [
                {"id": "sub-1", "title": "Loosen hinge", "completed": True},
                {"id": "sub-2", "title": "Replace bolt", "completed": False},
            ],
            "comments": [
                {"body": "Ordered the bolt"},
                {"body": "Still waiting"},
            ],
            "completed": False,
            "description": "The left hinge is loose",
        }

    async def update_task(
        self,
        task_id,
        *,
        title=None,
        description=None,
        priority=None,
        deadline=None,
        start=None,
        recurrence=None,
        estimate_minutes=None,
    ):
        self.calls.append(
            (
                "update_task",
                task_id,
                title,
                description,
                priority,
                deadline,
                start,
                recurrence,
                estimate_minutes,
            )
        )
        return {"id": task_id}

    async def move_task(self, task_id, project_id):
        self.calls.append(("move_task", task_id, project_id))
        return {"id": task_id, "project_id": project_id}

    async def move_tasks(self, task_ids, project_id):
        self.calls.append(("move_tasks", list(task_ids), project_id))
        return {"ids": list(task_ids), "project_id": project_id}

    async def schedule_task(self, task_id, due_date):
        self.calls.append(("schedule_task", task_id, due_date))
        return {"id": task_id}

    async def set_done(self, task_id, done):
        self.calls.append(("set_done", task_id, done))
        return {"id": task_id, "done": done}

    async def add_comment(self, task_id, comment):
        self.calls.append(("add_comment", task_id, comment))
        return {"id": task_id}

    async def trash_task(self, task_id):
        self.calls.append(("trash_task", task_id))
        return {"id": task_id}


class FakeNoteDiscovery:
    """Records calls and returns canned data."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    async def list_folders(self):
        self.calls.append(("list_folders",))
        return [
            {"path": "Journal", "note_count": 3},
            {"path": "Projects", "note_count": 12},
        ]

    async def list_notes(self, folder=None, limit=None, offset=None):
        self.calls.append(("list_notes", folder, limit, offset))
        return {
            "notes": [
                {
                    "path": "Projects/alpha.md",
                    "title": "alpha",
                    "modified": "2026-03-17",
                },
                {"path": "Projects/beta.md", "title": "beta"},
            ]
        }

    async def create_note(self, folder, name, content, tags=None):
        self.calls.append(("create_note", folder, name, content, tags))
        return {"success": True, "path": "Projects/alpha.md"}

    async def append_note(self, path, content, add_timestamp=False):
        self.calls.append(("append_note", path, content, add_timestamp))
        return {"success": True}

    async def edit_note(self, path, old_str, new_str):
        self.calls.append(("edit_note", path, old_str, new_str))
        return {"success": True, "path": path}

    async def move_note(self, old_path, new_path):
        self.calls.append(("move_note", old_path, new_path))
        return {"success": True, "oldPath": old_path, "newPath": new_path}

    async def delete_note(self, path):
        self.calls.append(("delete_note", path))
        return {"success": True, "message": "Note deleted successfully"}

    async def get_note(self, path):
        self.calls.append(("get_note", path))
        return {
            "path": path,
            "content": "# Alpha\n\nBody text here.",
            "metadata": {},
        }

    async def search_notes(
        self, query, folder=None, limit=None, offset=None, recursive=True
    ):
        self.calls.append(("search_notes", query, folder, limit, offset, recursive))
        return {
            "results": [
                {
                    "name": "docker-setup",
                    "path": "Projects/docker-setup.md",
                    "folder": "Projects",
                    "matches": [
                        {
                            "line_number": 14,
                            "context": 'run <mark class="search-highlight">compose</mark> up',
                        },
                        {"line_number": 40, "context": "second hit"},
                    ],
                }
            ],
            "query": query,
            "pagination": {"total": 1, "limit": 20, "offset": 0, "has_more": False},
        }


@pytest.fixture
def config() -> Config:
    return Config(
        todo_mcp_url="http://todo:9018/mcp",
        todo_api_token="ot-token",
        timezone_name="Europe/Berlin",
        notediscovery_url="http://notediscovery:8000",
        notediscovery_api_key="notes-key",
        mcp_auth_token=None,
        list_default_limit=20,
        list_max_limit=100,
    )


@pytest.fixture
def fakes():
    return FakeTodo(), FakeNoteDiscovery()


@pytest.fixture
def todo(fakes) -> FakeTodo:
    return fakes[0]


@pytest.fixture
def notediscovery(fakes) -> FakeNoteDiscovery:
    return fakes[1]


@pytest.fixture
async def client(
    todo: FakeTodo, notediscovery: FakeNoteDiscovery, config: Config
) -> AsyncGenerator[Client, None]:
    server = build_server(config, todo=todo, notediscovery=notediscovery)
    async with Client(server) as connected:
        yield connected


async def test_project_list_terse_output(client: Client) -> None:
    result = await client.call_tool("project_list", {})
    assert result.data == (
        f"Todo projects:\n- {PROJECT_ID} Beats (4 open)\n- proj-2 Work (1 open)"
    )


async def test_task_create_lands_in_inbox_by_default(
    client: Client, todo: FakeTodo
) -> None:
    result = await client.call_tool("task_create", {"title": "Fix the bike"})
    assert result.data == 'Created task created-id "Fix the bike" in the Inbox.'
    assert todo.calls == [
        ("create_task", "Fix the bike", None, None, None, None, None, None, None, None)
    ]


async def test_task_create_with_project_and_extras(
    client: Client, todo: FakeTodo
) -> None:
    result = await client.call_tool(
        "task_create",
        {
            "title": "Fix garage door",
            "project_id": PROJECT_ID,
            "description": "Left hinge is loose",
            "due_date": "2026-04-01",
            "priority": 1,
        },
    )
    assert f"in project {PROJECT_ID}" in result.data
    assert "due 2026-04-01" in result.data
    assert "priority 1" in result.data
    assert todo.calls == [
        (
            "create_task",
            "Fix garage door",
            PROJECT_ID,
            "Left hinge is loose",
            "2026-04-01",
            1,
            None,
            None,
            None,
            None,
        )
    ]


async def test_task_create_rejects_bad_due_date(client: Client) -> None:
    with pytest.raises(Exception, match="due_date"):
        await client.call_tool("task_create", {"title": "Bad", "due_date": "April 1st"})


async def test_task_create_rejects_bad_priority(client: Client) -> None:
    with pytest.raises(Exception, match="priority"):
        await client.call_tool("task_create", {"title": "Bad", "priority": 9})


async def test_task_list_terse_output(client: Client) -> None:
    result = await client.call_tool("task_list", {})
    assert result.data.startswith("Tasks:\n")
    assert (
        f"- {TASK_ID} Fix garage door (project Beats) due 2026-12-24 "
        "deadline 2026-12-22 [high]" in result.data
    )
    assert "- id-2 Buy milk (project Inbox) [default]" in result.data
    assert "Bucket" not in result.data
    assert "Status:" not in result.data


async def test_task_list_search_routes_to_search_and_filters_by_project(
    client: Client, todo: FakeTodo
) -> None:
    result = await client.call_tool(
        "task_list", {"search": "milk", "project_id": PROJECT_ID}
    )
    # Project-filtered search fetches unbounded, then filters, then pages.
    assert todo.calls == [("search_tasks", "milk", False, None)]
    # Only the project-matching task survives the client-side filter.
    assert f"- {TASK_ID} Fix garage door" in result.data
    assert "Buy milk" not in result.data


async def test_task_list_caps_limit(client: Client, todo: FakeTodo) -> None:
    await client.call_tool("task_list", {"limit": 500})
    # Page size clamps to 100; one extra probe row detects a next page.
    assert todo.calls[0][3] == 101


async def test_task_list_offset_pages_into_results(
    client: Client, todo: FakeTodo
) -> None:
    result = await client.call_tool("task_list", {"limit": 1, "offset": 1})
    assert "Buy milk" in result.data
    assert "Fix garage door" not in result.data
    assert todo.calls[0][3] == 3  # offset + limit + probe


async def test_task_list_rejects_negative_offset(client: Client) -> None:
    with pytest.raises(Exception, match="offset"):
        await client.call_tool("task_list", {"offset": -1})


async def test_task_list_empty(client: Client, todo: FakeTodo) -> None:
    todo.list_tasks = lambda **kw: _empty_list_tasks()
    result = await client.call_tool("task_list", {})
    assert result.data == "No matching tasks."


async def _empty_list_tasks():
    return []


async def test_task_comment(client: Client, todo: FakeTodo) -> None:
    result = await client.call_tool(
        "task_comment", {"task_id": TASK_ID, "comment": "Started."}
    )
    assert result.data == f"Comment added to task {TASK_ID}."
    assert todo.calls == [("add_comment", TASK_ID, "Started.")]


async def test_task_get_summary(client: Client) -> None:
    result = await client.call_tool("task_get", {"task_id": TASK_ID})
    assert result.data.startswith(f"Task {TASK_ID}: Fix garage door")
    assert "Due: 2026-12-24" in result.data
    assert "Deadline: 2026-12-22" in result.data
    assert "Start: 2026-12-20" in result.data
    assert "Recurrence: every week" in result.data
    assert "Estimate: 45 minutes" in result.data
    assert "Labels: home, urgent" in result.data
    assert "Section: Repairs" in result.data
    assert "  [x] Loosen hinge" in result.data
    assert "  [ ] Replace bolt" in result.data
    assert "Recent comments:" in result.data
    assert "  - Still waiting" in result.data
    assert "Project: Beats" in result.data
    assert "Priority: high" in result.data
    assert "Bucket" not in result.data
    assert "The left hinge is loose" in result.data


async def test_task_update_only_provided_fields(client: Client, todo: FakeTodo) -> None:
    result = await client.call_tool(
        "task_update",
        {"task_id": TASK_ID, "title": "Renamed", "due_date": "2026-05-01"},
    )
    assert todo.calls == [
        ("update_task", TASK_ID, "Renamed", None, None, None, None, None, None),
        ("schedule_task", TASK_ID, "2026-05-01"),
    ]
    assert result.data == f"Task {TASK_ID} updated (title, due_date)."


async def test_task_update_with_deadline(client: Client, todo: FakeTodo) -> None:
    result = await client.call_tool(
        "task_update", {"task_id": TASK_ID, "deadline": "2026-12-22"}
    )
    assert todo.calls == [
        ("update_task", TASK_ID, None, None, None, "2026-12-22", None, None, None)
    ]
    assert result.data == f"Task {TASK_ID} updated (deadline)."


async def test_task_create_and_update_with_new_fields(
    client: Client, todo: FakeTodo
) -> None:
    created = await client.call_tool(
        "task_create",
        {
            "title": "Daily standup",
            "deadline": "2026-12-31",
            "start": "someday",
            "recurrence": "every day",
            "estimate_minutes": 30,
        },
    )
    assert "deadline 2026-12-31" in created.data
    assert "start someday" in created.data
    assert "recurrence every day" in created.data
    assert "estimate 30 min" in created.data
    updated = await client.call_tool(
        "task_update",
        {"task_id": TASK_ID, "start": "2026-12-20", "estimate_minutes": 45},
    )
    assert updated.data == f"Task {TASK_ID} updated (start, estimate_minutes)."
    assert todo.calls[1] == (
        "update_task",
        TASK_ID,
        None,
        None,
        None,
        None,
        "2026-12-20",
        None,
        45,
    )
    with pytest.raises(Exception, match="start"):
        await client.call_tool("task_create", {"title": "X", "start": "next Friday"})
    with pytest.raises(Exception, match="estimate_minutes"):
        await client.call_tool("task_create", {"title": "X", "estimate_minutes": 0})


async def test_task_list_passes_filters(client: Client, todo: FakeTodo) -> None:
    result = await client.call_tool(
        "task_list",
        {
            "priority": 1,
            "view": "today",
            "blocked": False,
            "available": True,
            "label": "urgent",
        },
    )
    assert "Fix garage door" in result.data
    assert todo.calls[0] == (
        "list_tasks",
        None,
        False,
        21,
        None,
        1,
        "today",
        False,
        True,
        "urgent",
    )


async def test_task_list_rejects_bad_view_and_priority(client: Client) -> None:
    with pytest.raises(Exception, match="view"):
        await client.call_tool("task_list", {"view": "tomorrow"})
    with pytest.raises(Exception, match="priority"):
        await client.call_tool("task_list", {"priority": 9})


async def test_task_update_rejects_bad_deadline(client: Client) -> None:
    with pytest.raises(Exception, match="deadline"):
        await client.call_tool(
            "task_update", {"task_id": TASK_ID, "deadline": "2026-12-22T10:00:00"}
        )


async def test_task_move_to_project_and_inbox(client: Client, todo: FakeTodo) -> None:
    moved = await client.call_tool(
        "task_move", {"task_id": TASK_ID, "project_id": PROJECT_ID}
    )
    assert moved.data == f"Task {TASK_ID} moved to Beats."
    inbox = await client.call_tool("task_move", {"task_id": TASK_ID})
    assert inbox.data == f"Task {TASK_ID} moved to the Inbox."
    assert todo.calls == [
        ("list_projects",),
        ("move_task", TASK_ID, PROJECT_ID),
        ("move_task", TASK_ID, None),
    ]


async def test_task_move_batch(client: Client, todo: FakeTodo) -> None:
    result = await client.call_tool(
        "task_move", {"task_ids": [TASK_ID, "second-id"], "project_id": PROJECT_ID}
    )
    assert result.data == f"Tasks {TASK_ID}, second-id moved to Beats."
    assert todo.calls == [
        ("list_projects",),
        ("move_tasks", [TASK_ID, "second-id"], PROJECT_ID),
    ]


async def test_task_move_requires_exactly_one_id_form(
    client: Client, todo: FakeTodo
) -> None:
    with pytest.raises(Exception):  # noqa: B017 - FastMCP wraps ToolError
        await client.call_tool("task_move", {"project_id": PROJECT_ID})
    with pytest.raises(Exception):  # noqa: B017
        await client.call_tool(
            "task_move",
            {"task_id": TASK_ID, "task_ids": [TASK_ID], "project_id": PROJECT_ID},
        )
    assert todo.calls == []


async def test_task_update_rejects_bad_due_date(client: Client) -> None:
    with pytest.raises(Exception, match="due_date"):
        await client.call_tool(
            "task_update", {"task_id": TASK_ID, "due_date": "next Friday"}
        )


async def test_task_update_requires_a_field(client: Client) -> None:
    with pytest.raises(Exception, match="at least one field"):
        await client.call_tool("task_update", {"task_id": TASK_ID})


async def test_task_set_done_default_and_reopen(client: Client, todo: FakeTodo) -> None:
    done = await client.call_tool("task_set_done", {"task_id": TASK_ID})
    assert done.data == f"Task {TASK_ID} marked done."
    reopened = await client.call_tool(
        "task_set_done", {"task_id": TASK_ID, "done": False}
    )
    assert reopened.data == f"Task {TASK_ID} marked reopened."
    assert todo.calls == [
        ("set_done", TASK_ID, True),
        ("set_done", TASK_ID, False),
    ]


async def test_task_delete_trashes(client: Client, todo: FakeTodo) -> None:
    result = await client.call_tool("task_delete", {"task_id": TASK_ID})
    assert result.data == f"Task {TASK_ID} moved to the Trash."
    assert todo.calls == [("trash_task", TASK_ID)]


async def test_task_search_formats_and_caps(client: Client, todo: FakeTodo) -> None:
    result = await client.call_tool("task_search", {"query": "garage", "limit": 500})
    assert result.data.startswith('Tasks matching "garage":\n')
    assert f"- {TASK_ID} Fix garage door (project Beats) [high]" in result.data
    assert todo.calls == [("search_tasks", "garage", False, 101)]


async def test_task_search_empty(client: Client) -> None:
    class EmptySearch(FakeTodo):
        async def search_tasks(self, query, *, include_completed=False, limit=100):
            return []

    server = build_server(
        Config(
            todo_mcp_url="http://todo:9018/mcp",
            todo_api_token="ot-token",
            timezone_name="Europe/Berlin",
            notediscovery_url="http://notediscovery:8000",
            notediscovery_api_key="notes-key",
            mcp_auth_token=None,
            list_default_limit=20,
            list_max_limit=100,
        ),
        todo=EmptySearch(),
        notediscovery=FakeNoteDiscovery(),
    )
    async with Client(server) as c:
        result = await c.call_tool("task_search", {"query": "zzz"})
        assert result.data == 'No tasks matching "zzz".'


async def test_task_overview_groups_by_earliest_of_due_and_deadline(
    client: Client, todo: FakeTodo
) -> None:
    today = datetime.now(ZoneInfo("Europe/Berlin")).date()

    def make_task(task_id: str, title: str, due=None, deadline=None):
        return {
            "id": task_id,
            "title": title,
            "project": None,
            "project_id": None,
            "priority": 2,
            "due": due,
            "deadline": deadline,
            "completed": False,
        }

    async def overview_list_tasks(**kwargs):
        assert kwargs["include_completed"] is False
        assert kwargs["limit"] is None  # walk all open tasks, no due_to
        assert "due_to" not in kwargs
        return [
            # Deadline-only overdue task: the bug this fix addresses.
            make_task(
                "overdue", "Late", deadline=(today - timedelta(days=1)).isoformat()
            ),
            # Due-only, due today.
            make_task("today-id", "Now", due=today.isoformat()),
            # Deadline only, within window.
            make_task("soon", "Soon", deadline=(today + timedelta(days=3)).isoformat()),
            # Both dates: earliest (deadline) wins -> overdue, not upcoming.
            make_task(
                "both",
                "Both",
                due=(today + timedelta(days=5)).isoformat(),
                deadline=(today - timedelta(days=2)).isoformat(),
            ),
            # Neither date: skipped.
            make_task("unscheduled", "Someday"),
            # Beyond the window on both dates: skipped.
            make_task("far", "Far", due=(today + timedelta(days=20)).isoformat()),
        ]

    todo.list_tasks = overview_list_tasks  # type: ignore[method-assign]
    result = await client.call_tool("task_overview", {})
    assert "Overdue:\n- overdue Late" in result.data
    assert "- both Both" in result.data
    assert "Due today:\n- today-id Now" in result.data
    assert "Due within 7 days:\n- soon Soon" in result.data
    assert "Someday" not in result.data
    assert "Far" not in result.data


async def test_task_overview_all_clear(client: Client, todo: FakeTodo) -> None:
    async def no_tasks(**kwargs):
        return []

    todo.list_tasks = no_tasks  # type: ignore[method-assign]
    result = await client.call_tool("task_overview", {})
    assert (
        result.data
        == "No overdue tasks and nothing due or due by deadline in the next 7 days."
    )


async def test_task_overview_rejects_huge_window(client: Client) -> None:
    with pytest.raises(Exception, match="days must be between 1 and 30"):
        await client.call_tool("task_overview", {"days": 60})


async def test_note_list_passes_default_limit(client, fakes):

    await _call(client, "note_list", folder="Projects")

    call = fakes[1].calls[-1]

    assert call[1] == "Projects"

    assert call[2] == 20


async def test_note_create_builds_path_and_tags(client, fakes):

    result = await _call(
        client,
        "note_create",
        folder="Projects",
        name="alpha",
        content="# Alpha",
        tags=["python"],
    )

    text = result.content[0].text

    assert "Projects/alpha.md" in text

    assert fakes[1].calls[-1] == (
        "create_note",
        "Projects",
        "alpha",
        "# Alpha",
        ["python"],
    )


async def test_note_append_reports_target(client, fakes):

    result = await _call(client, "note_append", path="Journal/daily.md", content="Hi")

    assert "Journal/daily.md" in result.content[0].text


async def test_note_edit_passes_exact_strings(client, fakes):

    result = await _call(
        client, "note_edit", path="Projects/alpha.md", old_str="March", new_str="April"
    )

    assert fakes[1].calls[-1] == ("edit_note", "Projects/alpha.md", "March", "April")

    assert "Updated" in result.content[0].text


async def test_note_get_returns_content(client, fakes):

    result = await _call(client, "note_get", path="Projects/alpha.md")

    text = result.content[0].text

    assert "# Alpha" in text and "Body text here." in text

    assert fakes[1].calls[-1] == ("get_note", "Projects/alpha.md")


async def test_note_get_clips_very_long_content(config, fakes):

    class LongNote(FakeNoteDiscovery):
        async def get_note(self, path):

            return {"path": path, "content": "x" * 10_000, "metadata": {}}

    mcp = build_server(config, todo=FakeTodo(), notediscovery=LongNote())

    async with Client(mcp) as c:
        result = await _call(c, "note_get", path="big.md")

    text = result.content[0].text

    assert len(text) < 10_000

    assert "10,000" in text


async def test_note_search_formats_matches_and_strips_markup(client, fakes):

    result = await _call(client, "note_search", query="compose")

    text = result.content[0].text

    assert "Projects/docker-setup.md" in text

    assert "L14" in text and "L40" in text

    assert "compose up" in text

    assert "<mark>" not in text


async def test_note_search_passes_folder_and_default_limit(client, fakes):

    await _call(client, "note_search", query="compose", folder="Projects")

    assert fakes[1].calls[-1] == ("search_notes", "compose", "Projects", 20, None, True)


async def test_note_search_caps_limit_at_max(client, fakes):

    await _call(client, "note_search", query="compose", limit=500)

    assert fakes[1].calls[-1][3] == 100


async def test_note_move_reports_paths(client, fakes):

    result = await _call(client, "note_move", old_path="a.md", new_path="b/a.md")

    assert "a.md" in result.content[0].text and "b/a.md" in result.content[0].text


async def test_upstream_error_becomes_tool_error(config):

    fakes = FakeTodo(), FakeNoteDiscovery()

    class Broken(FakeNoteDiscovery):
        async def list_folders(self):

            raise NoteUpstreamError(
                "NoteDiscovery GET /api/graph failed (HTTP 500): boom"
            )

    mcp = build_server(config, todo=fakes[0], notediscovery=Broken())

    async with Client(mcp) as c:
        with pytest.raises(ToolError, match="boom"):
            await c.call_tool("folder_list", {})


async def test_note_delete_reports_path(client, fakes):

    result = await _call(client, "note_delete", path="Projects/alpha.md")

    assert "Projects/alpha.md" in result.content[0].text

    assert fakes[1].calls[-1] == ("delete_note", "Projects/alpha.md")


async def test_note_get_offset_paging(config, fakes):

    class LongNote(FakeNoteDiscovery):
        async def get_note(self, path):

            self.calls.append(("get_note", path))

            return {"path": path, "content": "y" * 7_000, "metadata": {}}

    mcp = build_server(config, todo=FakeTodo(), notediscovery=LongNote())

    async with Client(mcp) as c:
        first = await _call(c, "note_get", path="big.md")

        second = await _call(c, "note_get", path="big.md", offset=4000)

    first_text = first.content[0].text

    assert len(first_text) < 7_000

    assert "7,000" in first_text

    assert "offset=4000" in first_text

    second_text = second.content[0].text

    assert "clipped" not in second_text

    assert len(second_text) == 3_000
