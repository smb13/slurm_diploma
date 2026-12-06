import os
from pathlib import Path
from typing import TypedDict

from mcp.server.fastmcp import FastMCP

from app.kaneo.backend import Attachment, Kaneo

mcp = FastMCP("Kaneo Diploma")


class TaskResult(TypedDict):
    number: str
    status: str


class SearchResult(TypedDict):
    tasks: list[TaskResult]


def kaneo():
    return Kaneo(
        os.environ.get("KANEO_URL", "http://localhost:5173"),
        Path(os.environ.get("KANEO_MCP_KEY_FILE", "/run/kaneo-secrets/mcp-api-key")),
        os.environ.get("KANEO_PUBLIC_URL", "http://localhost:5173"),
    )


@mcp.tool()
def search_tasks_by_filename(filename: str) -> SearchResult:
    """Find DIP tasks by a case-insensitive substring in filenames or descriptions."""
    with kaneo() as api:
        return {"tasks": api.search(filename)}


@mcp.tool()
def transition_task(number: str, target: str) -> TaskResult:
    """Move a DIP task to any later board column by its name or slug."""
    with kaneo() as api:
        return api.transition(number, target)


@mcp.tool()
def create_task(
    description: str, title: str | None = None, files: list[Attachment] | None = None,
) -> TaskResult:
    """Create a DIP task in To Do with optional base64-encoded attachments."""
    with kaneo() as api:
        return api.create(description, title, files or [])


if __name__ == "__main__":
    mcp.run(transport="stdio")
