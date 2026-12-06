import csv
import fcntl
import json
import mimetypes
import os
import re
from http.cookiejar import CookieJar
from itertools import chain
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener

from app.kaneo.uploads import stage_attachment

API = "http://kaneo:5173/api"
ORIGIN = "http://localhost:5173"
WORKSPACE = "slurm-diploma"
ADMIN_EMAIL = "kaneo-admin@example.org"
MCP_EMAIL = "kaneo-mcp@example.org"
KEY_FILE = Path("/run/kaneo-secrets/mcp-api-key")
RESOURCES = Path("/resources")
SEED_MARKER = re.compile(r"<!-- slurm-diploma-seed: ([a-z0-9-]+) -->")


def request(client, path, *, body=None, method=None, headers=None, allow_unauthorized=False):
    request_headers = {"Accept": "application/json", "Origin": ORIGIN, **(headers or {})}
    data = None
    if body is not None:
        request_headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()

    method = method or ("POST" if body is not None else "GET")
    try:
        http_request = Request(API + path, data=data, headers=request_headers, method=method)
        with client.open(http_request, timeout=15) as response:
            return json.load(response)
    except HTTPError as error:
        if allow_unauthorized and error.code == 401:
            return None
        raise RuntimeError(f"Kaneo {method} {path} returned HTTP {error.code}") from None


def workspace_for(client, headers=None):
    workspaces = request(client, "/workspace", headers=headers, allow_unauthorized=True)
    return next((item for item in workspaces or [] if item["slug"] == WORKSPACE), None)


def setup_workflow(admin, project_id):
    columns = request(admin, f"/column/{project_id}")
    names = {column["name"].casefold() for column in columns}
    for slug, default_name, target_name in (
        ("in-review", "In Review", "Preview"),
        ("done", "Done", "Closed"),
    ):
        if target_name.casefold() in names:
            continue
        column = next(
            (item for item in columns if item["slug"] == slug and item["name"] == default_name), None
        )
        if column is not None:
            request(admin, f"/column/{column['id']}", method="PUT", body={"name": target_name})


def existing_seed_ids(member, project_id):
    page = 1
    seen = set()
    while True:
        board = request(member, f"/task/tasks/{project_id}?limit=100&page={page}")
        data = board["data"]
        tasks = chain(*(column["tasks"] for column in data["columns"]), data["archivedTasks"], data["plannedTasks"])
        for task in tasks:
            desc = task.get("description") or ""
            if task.get("descriptionDeferred"):
                desc = request(member, f"/task/{task['id']}/description?offset=0")["content"]
            seen.update(SEED_MARKER.findall(desc))
        if page >= board["pagination"]["totalPages"]:
            return seen
        page += 1


def seed_tasks(member, project_id):
    with (RESOURCES / "dip.csv").open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))
    seen = existing_seed_ids(member, project_id)
    public_api = os.environ.get("KANEO_PUBLIC_URL", ORIGIN).rstrip("/") + "/api"

    def post_json(path, body):
        return request(member, path, body=body)

    for row in rows:
        seed_id = row["seed_id"]
        if seed_id in seen:
            continue
        marker = f"<!-- slurm-diploma-seed: {seed_id} -->"
        parts = [marker, row["description"]]
        asset_ids = []
        for filename in filter(None, row["attachments"].split(";")):
            if Path(filename).name != filename:
                raise ValueError(f"Invalid seed attachment filename: {filename}")
            content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
            asset_id, tag = stage_attachment(
                post_json, project_id, filename, content_type, (RESOURCES / filename).read_bytes(), public_api,
            )
            parts.append(tag)
            asset_ids.append(asset_id)
        task = post_json(f"/task/{project_id}", {
            "title": row["title"], "description": "\n\n".join(parts),
            "priority": "no-priority", "status": row["status"], "draftAssetIds": asset_ids,
        })
        seen.add(seed_id)
        print(f"Seeded Kaneo task DIP-{task['number']} ({seed_id})")


def setup():
    admin = build_opener(HTTPCookieProcessor(CookieJar()))
    member = build_opener(HTTPCookieProcessor(CookieJar()))
    admin_credentials = {"email": ADMIN_EMAIL, "password": os.environ["KANEO_ADMIN_PASSWORD"]}
    member_credentials = {"email": MCP_EMAIL, "password": os.environ["KANEO_MCP_PASSWORD"]}

    if request(admin, "/auth/sign-in/email", body=admin_credentials, allow_unauthorized=True) is None:
        request(admin, "/auth/sign-up/email", body={**admin_credentials, "name": "Kaneo Admin"})
    admin_session = request(admin, "/auth/get-session")
    if "admin" not in admin_session["user"]["role"].split(","):
        raise RuntimeError("The Kaneo bootstrap account must be an instance administrator")

    workspace = workspace_for(admin)
    if workspace is None:
        workspace = request(admin, "/auth/organization/create", body={
            "name": "Slurm Diploma", "slug": WORKSPACE,
        })
    workspace_id = workspace["id"]
    projects = request(admin, f"/project?workspaceId={workspace_id}")
    project = next((item for item in projects if item["slug"].lower() == "dip"), None)
    if project is None:
        project = request(admin, "/project", body={
            "name": "Diploma", "workspaceId": workspace_id, "icon": "folder", "slug": "DIP",
        })
    setup_workflow(admin, project["id"])

    session = request(member, "/auth/sign-in/email", body=member_credentials, allow_unauthorized=True)
    if session is None or workspace_for(member) is None:
        invitation = request(admin, "/auth/organization/invite-member", body={
            "email": MCP_EMAIL, "role": "member", "organizationId": workspace_id, "resend": True,
        })
        invitation_id = invitation["id"]
        if session is None:
            request(member, "/auth/sign-up/email", body={**member_credentials, "name": "Kaneo MCP"},
                    headers={"X-Invitation-ID": invitation_id})
        request(member, "/auth/organization/accept-invitation", body={"invitationId": invitation_id})

    session = request(member, "/auth/get-session")
    membership = workspace_for(member)
    if session["user"]["role"] != "user" or not membership or membership["role"] != "member":
        raise RuntimeError(f"{MCP_EMAIL} must have roles user and member")
    seed_tasks(member, project["id"])

    if KEY_FILE.exists():
        headers = {"Authorization": f"Bearer {KEY_FILE.read_text().strip()}"}
        key_user = request(build_opener(), "/user/me", headers=headers, allow_unauthorized=True)
        if key_user is not None:
            if key_user["id"] != session["user"]["id"]:
                raise RuntimeError("The saved Kaneo API key belongs to a different user")
            return

    key = request(member, "/auth/api-key/create", body={"name": "slurm-diploma MCP"})["key"]
    with NamedTemporaryFile(mode="w", dir=KEY_FILE.parent, delete=False) as file:
        file.write(f"{key}\n")
    os.replace(file.name, KEY_FILE)


if __name__ == "__main__":
    with (KEY_FILE.parent / ".setup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        setup()
    print(f"Kaneo account ready: {MCP_EMAIL} (member of {WORKSPACE})")
