import asyncio
import runpy
from contextlib import asynccontextmanager, nullcontext
from unittest.mock import AsyncMock, MagicMock, Mock, call
from urllib.error import URLError

import pytest
import requests

from app.kaneo import backend, client, server, uploads

COLUMNS = [
    {"name": "To Do", "slug": "to-do", "position": 0},
    {"name": "Preview", "slug": "in-review", "position": 1},
    {"name": "Closed", "slug": "done", "position": 2},
]
TASK = {"id": "task", "number": 42, "status": "to-do", "workspaceId": "ws", "projectId": "project"}


@pytest.fixture
def api(tmp_path):
    return backend.Kaneo("http://kaneo/", tmp_path / "key", "http://public/")


def test_api_key_session(api, monkeypatch):
    session = Mock(headers={})
    monkeypatch.setattr(backend.requests, "Session", Mock(return_value=session))
    api.key_file.write_text("fixture-key\n")
    with api as opened:
        assert opened is api
        assert session.headers["Authorization"] == "Bearer fixture-key"
    session.close.assert_called_once()
    api.key_file.write_text(" ")
    with pytest.raises(backend.KaneoError, match="пуст"):
        api.__enter__()


@pytest.mark.parametrize("status,error", [
    (404, backend.KaneoNotFound), (403, backend.KaneoError), (429, backend.KaneoError),
])
def test_http_rejects_unsuccessful_responses(api, response, status, error):
    rejected = response(status=status)
    api.session = Mock()
    api.session.request.return_value = rejected
    with pytest.raises(error):
        api.request("GET", "/workspace")
    rejected.close.assert_called_once()


def test_http_retries_only_throttling_and_wraps_transport_errors(api, response, monkeypatch):
    sleep = Mock()
    monkeypatch.setattr(backend, "sleep", sleep)
    rejected, accepted = response(status=429, headers={"Retry-After": "2"}), response()
    api.session = Mock()
    api.session.request.side_effect = [rejected, accepted, requests.Timeout()]
    assert api.request("GET", "/workspace") is accepted
    assert api.session.request.call_count == 2
    sleep.assert_called_once_with(2)
    with pytest.raises(backend.KaneoError, match="не отвечает"):
        api.request("GET", "/workspace")


@pytest.mark.parametrize("name,data", [(" ", "YQ=="), ("bad\nname", "YQ=="), ("file", "?"), ("file", "")])
def test_attachment_validation(name, data):
    with pytest.raises(ValueError):
        backend.Attachment(filename=name, content_base64=data).decode()


@pytest.mark.parametrize("data", ["YWFhYWFh", "YWFh"])
def test_attachment_size(monkeypatch, data):
    monkeypatch.setattr(backend, "MAX_FILE_BYTES", 1)
    with pytest.raises(ValueError, match="10 МиБ"):
        backend.Attachment(filename="file.txt", content_base64=data).decode()


def test_project_lookup_and_task_number(api, response):
    api.request = Mock(side_effect=[
        response([{"slug": "other"}, {"slug": "slurm-diploma", "id": "ws"}]),
        response([{"slug": "dip", "id": "project"}]),
        response(COLUMNS),
        response(TASK),
    ])
    assert api.task_workflow(" dip-42 ") == (TASK, COLUMNS)
    assert api.request.call_args == call("GET", "/task/by-ticket-id/DIP-42", params={"projectId": "project"})
    with pytest.raises(ValueError, match="номер"):
        api.task_workflow("OTHER-42")
    api.request = Mock(return_value=response([]))
    with pytest.raises(backend.KaneoError, match="не найден"):
        api.project_id()


def test_deferred_description_is_reassembled(api, response):
    api.request = Mock(side_effect=[
        response({"content": "first ", "nextOffset": 6, "version": "v1"}),
        response({"content": "page", "nextOffset": None, "version": "v1"}),
    ])
    assert api.description({"id": "task", "descriptionDeferred": True}) == "first page"
    assert api.request.call_args.kwargs["params"] == {"offset": 6, "version": "v1"}


@pytest.mark.parametrize("disposition,expected", [
    ("attachment; filename=fallback.txt; filename*=UTF-8''%D1%84.txt", "ф.txt"),
    ("attachment; filename=fallback.txt", "fallback.txt"),
    ("", ""),
])
def test_asset_original_filename(api, response, disposition, expected):
    api.request = Mock(return_value=nullcontext(response(headers={"Content-Disposition": disposition})))
    assert api.asset_name("asset") == expected
    api.request.side_effect = backend.KaneoNotFound()
    assert api.asset_name("missing") == ""


def test_search_matches_descriptions_and_comments_across_pages(api, response):
    description = dict(TASK, id="desc", description="R%C3%A9sum%C3%A9&amp;")
    attached = dict(TASK, id="file", number=43, status="archived")
    missing = dict(TASK, id="missing", number=44, description="/api/asset/same")
    api.project_id = Mock(return_value="project")
    api.columns = Mock(return_value=COLUMNS)
    api.asset_name = Mock(side_effect=["other.txt", "RÉSUMÉ&.txt"])
    api.request = Mock(side_effect=[
        response({"data": {"columns": [{"tasks": [description, missing]}], "archivedTasks": [],
                           "plannedTasks": []}, "pagination": {"totalPages": 2}}),
        response([{"type": "system", "content": "/api/asset/ignored"}]),
        response({"data": {"columns": [], "archivedTasks": [attached], "plannedTasks": []},
                  "pagination": {"totalPages": 2}}),
        response([{"type": "comment", "content": "/api/asset/same /api/asset/wanted"}]),
    ])
    assert api.search(" résumé& ") == [
        {"number": "DIP-42", "status": "To Do"}, {"number": "DIP-43", "status": "archived"},
    ]
    assert api.asset_name.call_args_list == [call("same"), call("wanted")]
    with pytest.raises(ValueError, match="имя файла"):
        api.search(" ")


@pytest.mark.parametrize("current,target,expected,message", [
    ("to-do", "", None, "целевой"),
    ("to-do", "unknown", None, "отсутствует"),
    ("to-do", "preview", "done", "изменился"),
    ("closed", "preview", None, "вне колонок"),
    ("done", "preview", None, "правее"),
])
def test_invalid_transitions_do_not_write(api, current, target, expected, message):
    api.task_workflow = Mock(return_value=(dict(TASK, status=current), COLUMNS))
    api.request = Mock()
    with pytest.raises(ValueError, match=message):
        api.transition("DIP-42", target, expected)
    api.request.assert_not_called()


def test_forward_transition_and_ambiguous_column(api, response):
    api.task_workflow = Mock(return_value=(TASK, COLUMNS))
    api.request = Mock(return_value=response(dict(TASK, status="done")))
    assert api.transition("DIP-42", " CLOSED ", "to-do")["status"] == "Closed"
    api.request.assert_called_once_with("PUT", "/task/status/task", json={"status": "done"})
    api.task_workflow.return_value = (TASK, COLUMNS + [{"name": "Closed", "slug": "closed", "position": 3}])
    with pytest.raises(ValueError, match="нескольким"):
        api.transition("DIP-42", "closed")


def test_create_stages_attachments_and_uses_returned_ids(api, response, monkeypatch):
    file = backend.Attachment(filename="one.txt", content_base64="YQ==", content_type=" ")
    def stage(post, project, name, mime, content, public_api):
        assert (project, name, mime, content, public_api) == (
            "project", "one.txt", "application/octet-stream", b"a", "http://public/api",
        )
        return post("/stage", {"size": 1})["id"], "attachment-tag"

    monkeypatch.setattr(backend, "stage_attachment", stage)
    api.project_id = Mock(return_value="project")
    api.columns = Mock(return_value=COLUMNS)
    api.request = Mock(side_effect=[response({"id": "asset"}), response(TASK)])
    assert api.create(" First line\nmore", None, [file])["number"] == "DIP-42"
    assert api.request.call_args.kwargs["json"] == {
        "title": "First line", "description": "First line\nmore\n\nattachment-tag",
        "priority": "no-priority", "status": "to-do", "draftAssetIds": ["asset"],
    }
    api.columns.return_value = []
    with pytest.raises(backend.KaneoError, match="To Do"):
        api.create("description", "title", [])
    with pytest.raises(ValueError, match="описание"):
        api.create(" ", None, [])
    with pytest.raises(ValueError, match="название"):
        api.create("description", " ", [])
    with pytest.raises(ValueError, match="файлов"):
        api.create("description", None, [file] * 101)
    monkeypatch.setattr(backend, "stage_attachment", Mock(side_effect=uploads.UploadError("upload failed")))
    with pytest.raises(backend.KaneoError, match="upload failed"):
        api.stage_file("project", file, b"a")


def test_presigned_upload_finalizes_and_escapes_html(monkeypatch):
    post = Mock(side_effect=[
        {"uploadUrl": "https://s3.test/upload", "key": "key", "headers": {"X-Test": "yes"}},
        {"id": "asset"},
    ])
    transport = Mock(return_value=nullcontext())
    monkeypatch.setattr(uploads, "urlopen", transport)
    asset, html = uploads.stage_attachment(post, "project", 'a".txt', "text/plain", b"x", "http://public/api")
    request = transport.call_args.args[0]
    assert request.method == "PUT" and request.data == b"x"
    assert request.get_header("X-test") == "yes"
    assert asset == "asset" and 'filename="a&quot;.txt"' in html
    assert post.call_args.args[1] == {
        "filename": 'a".txt', "contentType": "text/plain", "size": 1, "surface": "description", "key": "key",
    }
    transport.side_effect = URLError("unavailable")
    post.reset_mock(side_effect=True, return_value=True)
    post.return_value = {"uploadUrl": "https://s3.test/upload", "headers": {}}
    with pytest.raises(uploads.UploadError):
        uploads.stage_attachment(post, "project", "a.txt", "text/plain", b"x", "http://public/api")
    post.assert_called_once()


def test_registered_server_tools_delegate_and_build_public_link(monkeypatch):
    api = Mock(public_api="https://kaneo.test/api")
    api.search_files.return_value = [TASK]
    api.task_workflow.return_value = (TASK, COLUMNS)
    api.transition.return_value = {"status": "Closed"}
    api.create.return_value = {"number": "DIP-42"}
    monkeypatch.setattr(server, "kaneo", lambda: nullcontext(api))
    assert server.search_tasks_by_filename("main", ["other"]) == {"tasks": [TASK]}
    api.search_files.assert_called_once_with(["main", "other"])
    assert server.get_task_workflow("DIP-42")["url"] == "https://kaneo.test/dashboard/workspace/ws/project/project/task/task"
    assert server.transition_task("DIP-42", "Closed", "in-review")["status"] == "Closed"
    api.transition.assert_called_once_with("DIP-42", "Closed", "in-review")
    assert server.create_task("draft")["number"] == "DIP-42"
    api.create.assert_called_once_with("draft", None, [])
    run = Mock()
    monkeypatch.setattr(server.FastMCP, "run", run)
    runpy.run_path(server.__file__, run_name="__main__")
    run.assert_called_once_with(transport="stdio")


def test_stdio_client_uses_only_kaneo_configuration(monkeypatch):
    monkeypatch.setenv("KANEO_URL", "http://kaneo.test")
    monkeypatch.setenv("OPENROUTER_API_KEY", "never-forward")
    session = AsyncMock()
    session.call_tool.return_value = "result"
    constructor = MagicMock()
    constructor.return_value.__aenter__.return_value = session
    monkeypatch.setattr(client, "ClientSession", constructor)
    parameters = []

    @asynccontextmanager
    async def open_stdio(server_parameters):
        parameters.append(server_parameters)
        yield "read", "write"

    monkeypatch.setattr(client, "stdio_client", open_stdio)
    assert asyncio.run(client.call_tool("lookup", {"name": "file"})) == "result"
    assert parameters[0].env["KANEO_URL"] == "http://kaneo.test"
    assert "OPENROUTER_API_KEY" not in parameters[0].env
    session.initialize.assert_awaited_once()
    session.call_tool.assert_awaited_once_with("lookup", {"name": "file"})
