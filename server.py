"""Minimal read-only MCP server for a Postgres database.

How it works:
  Claude Code starts this script and talks to it over stdin/stdout (the "stdio"
  transport). The MCP SDK handles that protocol; we only define the tools.

Safety layers (outermost first):
  1. Every query runs in a READ ONLY transaction that is always rolled back.
  2. Each query has a statement timeout and a row limit.
  3. The login (claude_ro) only has SELECT rights and is read-only by default.
     This is the real guarantee: Postgres enforces it whatever SQL is sent.

Password:
  DATABASE_URI has no password. libpq (the Postgres client library under
  psycopg) reads it from %APPDATA%\\postgresql\\pgpass.conf on its own.

Note: never print() to stdout here: stdout carries the MCP protocol messages.
Log to stderr instead.
"""

import json
import os
import sys
from typing import Any

import psycopg
from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations

DATABASE_URI = os.environ.get("DATABASE_URI", "postgresql://claude_ro@localhost:5432/notes")
STATEMENT_TIMEOUT_MS = 10_000
MAX_ROWS_LIMIT = 1000

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

mcp = MCPServer(
    "notes-db",
    instructions="Read-only access to the local 'notes' Postgres database. "
    "Use list_tables first, then describe_table, then run_query.",
)


def log(msg: str) -> None:
    print(f"[notes-db] {msg}", file=sys.stderr, flush=True)


def _query(sql: str, params: tuple | None = None, max_rows: int = MAX_ROWS_LIMIT) -> dict[str, Any]:
    """Run one statement in a read-only transaction and return columns/rows."""
    with psycopg.connect(DATABASE_URI, connect_timeout=5) as conn:
        conn.read_only = True  # transaction starts as BEGIN READ ONLY
        try:
            with conn.cursor() as cur:
                cur.execute(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}")
                # prepare=True makes Postgres parse this as a prepared statement,
                # which can only hold ONE command: "SELECT 1; COMMIT; ..." is
                # rejected outright instead of escaping the read-only transaction.
                cur.execute(sql, params, prepare=True)
                if cur.description is None:
                    return {"columns": [], "rows": [], "row_count": 0, "truncated": False,
                            "status": cur.statusmessage}
                columns = [d.name for d in cur.description]
                rows = cur.fetchmany(max_rows + 1)
                truncated = len(rows) > max_rows
                rows = rows[:max_rows]
                return {"columns": columns, "rows": [list(r) for r in rows],
                        "row_count": len(rows), "truncated": truncated}
        finally:
            conn.rollback()  # never keep anything, even if Postgres would allow it


def _to_text(result: Any) -> str:
    # default=str turns dates, decimals, UUIDs, etc. into readable strings
    return json.dumps(result, default=str, indent=2)


@mcp.tool(annotations=READ_ONLY)
def list_tables() -> str:
    """List tables and views in all non-system schemas, with estimated row counts.

    Row counts come from Postgres statistics (fast but approximate). -1 means the
    table has never been analyzed; use run_query with count(*) for an exact number.
    """
    result = _query(
        """
        SELECT n.nspname AS schema,
               c.relname AS name,
               CASE c.relkind WHEN 'r' THEN 'table' WHEN 'v' THEN 'view'
                              WHEN 'm' THEN 'materialized view' WHEN 'p' THEN 'partitioned table'
                              WHEN 'f' THEN 'foreign table' END AS type,
               c.reltuples::bigint AS estimated_rows
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind IN ('r', 'v', 'm', 'p', 'f')
          AND n.nspname NOT IN ('pg_catalog', 'information_schema')
          AND n.nspname NOT LIKE 'pg_toast%'
        ORDER BY 1, 2
        """
    )
    return _to_text(result)


@mcp.tool(annotations=READ_ONLY)
def describe_table(table: str, schema: str = "public") -> str:
    """Show a table's columns, constraints (primary/foreign/unique keys, checks) and indexes."""
    columns = _query(
        """
        SELECT column_name, data_type, is_nullable, column_default
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s
        ORDER BY ordinal_position
        """,
        (schema, table),
    )
    if columns["row_count"] == 0:
        return f"No table or view named {schema}.{table} (or no permission to see it)."

    constraints = _query(
        """
        SELECT con.conname AS name,
               CASE con.contype WHEN 'p' THEN 'primary key' WHEN 'f' THEN 'foreign key'
                                WHEN 'u' THEN 'unique' WHEN 'c' THEN 'check'
                                WHEN 'x' THEN 'exclusion' ELSE con.contype::text END AS type,
               pg_get_constraintdef(con.oid) AS definition
        FROM pg_constraint con
        JOIN pg_class c ON c.oid = con.conrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relname = %s
        ORDER BY 1
        """,
        (schema, table),
    )
    indexes = _query(
        "SELECT indexname AS name, indexdef AS definition FROM pg_indexes "
        "WHERE schemaname = %s AND tablename = %s ORDER BY 1",
        (schema, table),
    )
    return _to_text({"table": f"{schema}.{table}", "columns": columns,
                     "constraints": constraints, "indexes": indexes})


@mcp.tool(annotations=READ_ONLY)
def run_query(sql: str, max_rows: int = 100) -> str:
    """Run ONE read-only SQL statement (e.g. SELECT) and return the results as JSON.

    Runs in a read-only transaction that is always rolled back, with a 10 second
    timeout. Only one statement per call. max_rows is capped at 1000; the result
    says "truncated": true if more rows were available.
    """
    max_rows = max(1, min(int(max_rows), MAX_ROWS_LIMIT))
    try:
        return _to_text(_query(sql, max_rows=max_rows))
    except psycopg.Error as e:
        # Return the database error as text so the caller can fix the query
        return f"Query failed: {type(e).__name__}: {str(e).strip()}"


if __name__ == "__main__":
    log(f"starting; database={DATABASE_URI}")
    mcp.run()  # stdio transport
