# /// script
# requires-python = ">=3.10"
# dependencies = ["mcp==1.29.0"]
# ///
"""Private stdio tools for owner-authorized MCP clients on the Command Center host."""
from typing import Literal

from mcp.server.fastmcp import FastMCP
from personal_kanban import Board

Kind = Literal["task", "idea", "goal", "waiting"]

server = FastMCP("Command Center tasks", instructions=(
    "Use this board for the owner's personal task requests, including transcribed voice messages. "
    "Create or update the task before confirming it. Preserve the request ID on retries, "
    "return its URL, and use the day view for today's plan. Cards have a kind: task (дело, default), "
    "idea (💡 идея), goal (🎯 цель) or waiting (⏳ жду от других)."
))


@server.tool()
def create_task(title: str, source_key: str, project: str = "Личное",
                plan: str = "", due: str = "", kind: Kind = "task") -> dict:
    """Create one owner-requested task. Reuse the original message/request ID on retries.
    For 'на сегодня' use today's Paris date as plan. Only set due for an explicit deadline.
    Return the saved issue URL to the user. kind: task (default), idea, goal or waiting.
    """
    return Board().apply("create_task", locals())


@server.tool()
def list_tasks(view: Literal["open", "day", "overdue", "all"] = "open", kind: Kind | None = None) -> list[dict]:
    """Read current cards, with stable ID, kind and revision for edits. Optional kind filter;
    the day and overdue views hold only tasks."""
    return Board().apply("list_tasks", {"view": view} if kind is None else {"view": view, "kind": kind})


@server.tool()
def update_task(id: int, revision: str, status: Literal["todo", "doing", "done"] | None = None,
                plan: str | None = None, due: str | None = None, kind: Kind | None = None) -> dict:
    """Update one existing card at its observed revision. Empty date clears it. kind changes the card type."""
    return Board().apply("update_task", {k: v for k, v in locals().items() if v is not None})


if __name__ == "__main__":
    server.run(transport="stdio")
