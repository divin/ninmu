# Ninmu 任務

**Ninmu (任務, *task*) is a self-hosted MCP server that exposes a focused tool set for [OpenTodo](https://github.com/gamosoft/opentodo) tasks and [NoteDiscovery](https://github.com/gamosoft/NoteDiscovery) notes.** It is built for local LLMs with small context windows: instead of the 30 tools OpenTodo's MCP server exposes, Ninmu offers exactly **20 terse tools** whose responses are short, pre-summarized strings.

Ninmu talks to the todo app through its MCP endpoint and to NoteDiscovery through its REST API.

Task and project ids are UUID strings. A task created without a project lands in the Inbox. Priority is 1 (highest) to 4 (default), and `task_delete` moves a task to the Trash rather than deleting it outright.

## 🛠️ Tools

| Tool | Purpose |
|------|---------|
| `project_list` | List todo projects (id, name, open task count) |
| `task_create` | Create a task (title, optional project, description, due date, priority) |
| `task_list` | Find tasks (project filter, search text, done hidden by default) |
| `task_get` | Fetch one task by id (title, description, due date, project, priority) |
| `task_update` | Update a task's title, description, due date, deadline, or priority |
| `task_move` | Move a task to another project, or to the Inbox |
| `task_set_done` | Mark a task done, or reopen it |
| `task_comment` | Add a comment to a task |
| `task_delete` | Move a task to the Trash by id |
| `task_search` | Search tasks across ALL projects by text (finds the project for you) |
| `task_overview` | Overdue + due-today + due-within-N-days tasks across all projects |
| `folder_list` | List note folders with note counts |
| `note_list` | List notes in a folder (paginated, default 20) |
| `note_get` | Read a note's full markdown content by path (long notes clipped) |
| `note_search` | Full-text search across notes (paths, line numbers, snippets) |
| `note_create` | Create a note (folder + name + content, optional tags) |
| `note_append` | Append content to an existing note (optional timestamp) |
| `note_edit` | Replace one exact occurrence of text in a note |
| `note_move` | Move or rename a note |
| `note_delete` | Permanently delete a note by path |

Responses are terse ("Created task 6a8cd856-… \"Fix garage door\" in the Inbox."),
list endpoints default to 20 items with a hard max of 100 and tell you when
results were truncated.

## 🧠 Notes on behavior

- **Due dates are floating.** `due_date` accepts an ISO date or datetime; the wall-clock time is pinned to the `TIMEZONE` setting (default `Europe/Berlin`) and any offset in the input is superseded by it.
- **`folder_list` derives folders from the note graph**, so empty folders do
  not appear (NoteDiscovery's REST API has no folder-list endpoint).
- **Tags are YAML frontmatter.** `note_create` with tags prepends
  `tags: [...]` frontmatter, which is how NoteDiscovery models tags.

## 🚀 Deployment

```bash
cp example.env .env   # fill in URLs and tokens
docker compose up -d
```

The MCP endpoint is served over streamable HTTP at `http://<host>:9093/mcp`
(see `docker-compose.yaml`). Optional bearer auth via `NINMU_AUTH_TOKEN`.

### Connecting a client

```json
{
  "mcpServers": {
    "ninmu": {
      "type": "http",
      "url": "http://198.51.100.20:9093/mcp"
    }
  }
}
```

With `NINMU_AUTH_TOKEN` set, add `"headers": {"Authorization": "Bearer <token>"}`.

## 🧪 Development

Use Python 3.12, [`uv`](https://github.com/astral-sh/uv), and [`just`](https://just.systems/man/en/):

```bash
just          # format, lint, isort, test
just check    # type check + format/lint verification
just test     # pytest
just run      # run the server locally (uses .env)
```

## ⚙️ Configuration

See `example.env` for every variable: `TODO_MCP_URL`/`TODO_API_TOKEN`
(required), `NOTEDISCOVERY_URL` (required) and `NOTEDISCOVERY_API_KEY`
(optional — omit when NoteDiscovery runs without authentication), plus
optional `TIMEZONE`, `NINMU_AUTH_TOKEN`, `LIST_DEFAULT_LIMIT`,
`LIST_MAX_LIMIT`, `CORS_ORIGINS`.

## 📄 License

Licensed under the GNU Affero General Public License v3.0 — see [LICENSE](LICENSE).
