# notes-db: a minimal read-only Postgres MCP server for Claude Code

A small, readable [MCP](https://modelcontextprotocol.io) server (~150 lines of Python) that gives
Claude Code **read-only** access to a PostgreSQL database, plus a `db-analyst` subagent that uses it.

It is built for investigation: let Claude explore and query a database **without ever giving it
the password, and without any way to change data**.

```
Claude Code ──► db-analyst subagent ──► notes-db MCP server ──► PostgreSQL
                (only the 3 DB tools)   (stdio, this repo)      (read-only role)
```

## Tools

| Tool | What it does |
|---|---|
| `list_tables` | Tables and views in non-system schemas, with estimated row counts |
| `describe_table` | Columns, constraints (PK/FK/unique/check) and indexes of one table |
| `run_query` | Runs **one** SQL statement in a read-only transaction; 10 s timeout; 100 rows by default, max 1000 |

## Safety model

Writes are blocked by several independent layers. The last one is the real guarantee.

1. **Subagent**: `db-analyst` can only call the three tools above. It has no shell and no file access.
2. **Server**: every query runs in a `READ ONLY` transaction that is always rolled back, with a statement
   timeout and row limit. Queries are sent as prepared statements, so multi-statement tricks like
   `COMMIT; DROP TABLE ...` are rejected by Postgres.
3. **Database role**: the server connects as a dedicated role that has only `SELECT` rights and is
   read-only by default. **Postgres enforces this whatever SQL is sent.**

**The password is never in this repo, in `.mcp.json`, or in the conversation.** The server's
connection string has no password. libpq (the Postgres client library) reads it from your
[password file](https://www.postgresql.org/docs/current/libpq-pgpass.html).

## Requirements

- [Claude Code](https://code.claude.com/docs)
- [uv](https://docs.astral.sh/uv/) (it installs Python 3.12+ and the dependencies automatically)
- A PostgreSQL database you can create a role in (tested with PostgreSQL 17)

## Setup

### 1. Create a read-only role

Connect as a superuser or the database owner (for example `psql -U postgres -d notes`) and run:

```sql
CREATE ROLE claude_ro LOGIN;
GRANT CONNECT ON DATABASE notes TO claude_ro;
GRANT USAGE ON SCHEMA public TO claude_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO claude_ro;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO claude_ro;
ALTER ROLE claude_ro SET default_transaction_read_only = on;
```

Then set its password interactively, so it doesn't end up in your shell history:

```sql
\password claude_ro
```

Replace `notes` / `public` with your database and schema. `ALTER DEFAULT PRIVILEGES` only covers
tables created later by the role that runs it. Grant `SELECT` on tables created by other roles
separately.

### 2. Store the password in the libpq password file

| OS | File |
|---|---|
| Windows | `%APPDATA%\postgresql\pgpass.conf` |
| macOS / Linux | `~/.pgpass` (run `chmod 600 ~/.pgpass`, or libpq ignores it) |

The file holds one line in the form `host:port:database:user:password`:

```
localhost:5432:notes:claude_ro:YOUR_PASSWORD
```

On Windows, save it as plain UTF-8 **without a BOM**, and check that Notepad didn't add a hidden
`.txt` extension.

### 3. (Recommended) Stop Claude's file tools from reading the password file

Add deny rules to your user settings (`~/.claude/settings.json`):

```json
{
  "permissions": {
    "deny": [
      "Read(~/AppData/Roaming/postgresql/**)",
      "Edit(~/AppData/Roaming/postgresql/**)"
    ]
  }
}
```

On macOS / Linux, use `Read(~/.pgpass)` and `Edit(~/.pgpass)` instead. These rules cover Claude's file
tools, not every possible shell command. That's why the read-only role in step 1 matters most.

### 4. Point the server at your database

Edit `DATABASE_URI` in [`.mcp.json`](.mcp.json). It must **not** contain a password:

```json
"env": {
  "DATABASE_URI": "postgresql://claude_ro@localhost:5432/notes"
}
```

### 5. Start Claude Code in this folder

Open Claude Code in the repo root and approve the `notes-db` project MCP server when asked. Run
`/mcp` to check that it's connected and lists its 3 tools.

## Usage

Ask Claude directly ("list the tables in the notes database") or use the subagent:

> Use the db-analyst agent to profile the database.

The subagent works in its own context and returns a short report with findings, the SQL it used, and
suggestions. It marks anything that would need write access as not done.

## Project layout

```
.mcp.json                       # Claude Code project MCP config (starts the server with uv)
.claude/agents/db-analyst.md    # read-only analyst subagent (tools + instructions)
mcp_server/
  server.py                     # the MCP server
  pyproject.toml                # pinned dependencies: mcp==2.3.0, psycopg[binary]==3.3.10
  uv.lock
```

## Running the server manually

```bash
uv run --directory mcp_server server.py
```

It speaks MCP over stdin/stdout, so it waits silently for a client. Logs go to stderr.
`DATABASE_URI` defaults to `postgresql://claude_ro@localhost:5432/notes`.

## Limitations

- Read-only by design. There is no write tool.
- `list_tables` row counts are Postgres estimates (`-1` = never analyzed). Use `run_query` with
  `count(*)` for exact numbers.
- Opens one connection per tool call. That's simple and fine for interactive use, but not built for
  heavy traffic.
- Written against MCP Python SDK **2.x** (`MCPServer`; the v1 `FastMCP` name no longer exists).
# Claude_code_mcp_sub_agent
