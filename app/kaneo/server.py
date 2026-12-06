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


class Column(TypedDict):
    name: str
    slug: str
    position: int


class TaskWorkflow(TypedDict):
    number: str
    status_slug: str
    url: str
    columns: list[Column]


def kaneo():
    return Kaneo(
        os.environ.get("KANEO_URL", "http://localhost:5173"),
        Path(os.environ.get("KANEO_MCP_KEY_FILE", "/run/kaneo-secrets/mcp-api-key")),
        os.environ.get("KANEO_PUBLIC_URL", "http://localhost:5173"),
    )


@mcp.tool()
def search_tasks_by_filename(filename: str, alternative_names: list[str] | None = None) -> SearchResult:
    """Find DIP tasks by a case-insensitive substring in filenames or descriptions."""
    with kaneo() as api:
        return {"tasks": api.search_files([filename, *(alternative_names or [])])}


@mcp.tool()
def get_task_workflow(number: str) -> TaskWorkflow:
    """Read the task URL, current status slug and ordered workflow columns."""
    with kaneo() as api:
        task, columns = api.task_workflow(number)
        url = (
            f"{api.public_api.removesuffix('/api')}/dashboard/workspace/{task['workspaceId']}"
            f"/project/{task['projectId']}/task/{task['id']}"
        )
        return {
            "number": f"DIP-{task['number']}", "status_slug": task["status"], "url": url,
            "columns": [{key: col[key] for key in ("name", "slug", "position")} for col in columns],
        }


@mcp.tool()
def transition_task(number: str, target: str, expected_status: str | None = None) -> TaskResult:
    """Move a DIP task to any later board column by its name or slug."""
    with kaneo() as api:
        return api.transition(number, target, expected_status)


@mcp.tool()
def create_task(
    description: str, title: str | None = None, files: list[Attachment] | None = None,
) -> TaskResult:
    """Create a DIP task in To Do with optional base64-encoded attachments."""
    with kaneo() as api:
        return api.create(description, title, files or [])


if __name__ == "__main__":
    mcp.run(transport="stdio")
