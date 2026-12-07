import io
import json
from queue import Empty
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call, patch

import httpx
import pytest
from openai import AuthenticationError
from psycopg import OperationalError
from websockets.exceptions import WebSocketException

from app.mattermost import attachments, bot, workflow


@pytest.fixture
def service(monkeypatch):
    for name in ("make_llm", "Observability", "Classifier", "KaneoAgent", "build_graph"):
        monkeypatch.setattr(workflow, name, Mock())
    conn = MagicMock()
    pool = Mock()
    pool.connection.return_value = conn
    monkeypatch.setattr(workflow, "open_workflow_storage", Mock(return_value=(pool, "checkpointer")))
    driver = Mock()
    driver.posts.create_post.return_value = {"id": "message"}
    return workflow.MattermostWorkflow(driver, "fixture-token", "bot", "support", "http://mattermost")


def sql(service):
    return service.records.connection.return_value.__enter__.return_value.execute


def post(**extra):
    return {"id": "root", "user_id": "customer", "channel_id": "channel",
            "message": "root message", "create_at": 1000, **extra}


def state(**extra):
    return {
        "request_id": "root", "thread_id": "root", "requester": "customer", "channel_id": "channel",
        "message": "context", "tasks": [{"number": "DIP-1", "status": "To Do"}],
        "created": {}, "escalation": False, "outcomes": {}, "pending": {"DIP-1": "http://kaneo/task"},
        "deadline": 200, **extra,
    }


def snapshot(values=None, next_nodes=(), stage=None):
    tasks = [SimpleNamespace(interrupts=[SimpleNamespace(value={"stage": stage})])] if stage else []
    return SimpleNamespace(values=state() if values is None else values, next=next_nodes, tasks=tasks)


@pytest.mark.parametrize("event_type,extra", [
    ("hello", {}), ("posted", {"channel_id": "another"}), ("posted", {"root_id": "old-root"}),
    ("posted", {"user_id": "bot"}), ("posted", {"type": "system"}), ("posted", {"delete_at": 1}),
    ("posted", {"props": {"from_bot": "true"}}),
])
def test_bot_ignores_non_request_posts(monkeypatch, event_type, extra):
    timer = Mock()
    monkeypatch.setattr(bot, "Timer", timer)
    data = {"event": event_type, "data": {"post": json.dumps(post(**extra))}}
    bot.dispatch_post(Mock(bot_id="bot"), data, "channel", 5)
    timer.assert_not_called()


def test_bot_schedules_root_after_capture_window(monkeypatch, service):
    monkeypatch.setattr(bot.time, "time", lambda: 2)
    timer = Mock()
    monkeypatch.setattr(bot, "Timer", timer)
    data = {"event": "posted", "data": {"post": json.dumps(post())}}
    bot.dispatch_post(service, data, "channel", 5)
    assert timer.call_args.args == (4, service.jobs.put)
    assert timer.call_args.kwargs["args"] == ((service.start_request, (post(), 6000)),)
    assert timer.return_value.daemon
    timer.return_value.start.assert_called_once()


def test_bot_reconnects_then_reports_terminal_websocket_failure(settings, monkeypatch):
    driver = Mock()
    driver.login.return_value = {"id": "bot", "username": "bot"}
    driver.users.get_user_by_username.return_value = {"id": "support"}
    driver.channels.get_channel_by_name_and_team_name.return_value = {"id": "channel"}
    monkeypatch.setattr(bot, "Driver", Mock(return_value=driver))
    monkeypatch.setattr(bot, "MattermostWorkflow", Mock())
    dispatch = Mock()
    monkeypatch.setattr(bot, "dispatch_post", dispatch)
    sleep = Mock()
    monkeypatch.setattr(bot.time, "sleep", sleep)
    first = MagicMock()
    first.__enter__.return_value = [json.dumps({"event": "hello"})]
    connect = Mock(side_effect=[first, OSError("network down"), WebSocketException("bad frame")])
    monkeypatch.setattr(bot, "connect", connect)
    with pytest.raises(RuntimeError, match="bad frame"):
        bot.run_bot(settings, "fixture-token")
    assert connect.call_args.args[0] == "wss://mattermost.test:8065/api/v4/websocket"
    assert connect.call_args.kwargs["additional_headers"] == {"Authorization": "Bearer fixture-token"}
    assert dispatch.call_args.args[2:] == ("channel", 5)
    assert sleep.call_args_list == [call(2), call(2)]


def test_replies_are_bound_to_author_and_saved_once(service):
    sql(service).return_value.fetchone.side_effect = [None, ("message",)]
    service.reply(state(), "user", "question", actor="customer")
    service.reply(state(), "user", "question", actor="customer")
    service.driver.posts.create_post.assert_called_once()
    sent = service.driver.posts.create_post.call_args.args[0]
    assert sent["root_id"] == "root" and sent["channel_id"] == "channel"
    actions = sent["props"]["attachments"][0]["actions"]
    for action, expected in zip(actions, (True, False)):
        context = action["integration"]["context"]
        assert context["yes"] is expected
        assert service.accepts({"context": context, "user_id": "customer"})
        assert not service.accepts({"context": context, "user_id": "someone else"})
        assert not service.accepts({"context": {**context, "yes": not expected}, "user_id": "customer"})
    assert call("INSERT INTO workflow_posts VALUES (%s, %s, %s)", ("root", "user", "message")) in sql(service).call_args_list


def test_publish_prompts_and_final_results(service, monkeypatch):
    service.reply = Mock()
    service.post_once = Mock()
    service.finish_request = Mock()
    service.driver.channels.create_direct_message_channel.return_value = {"id": "dm"}
    service.publish(snapshot(stage="user"))
    assert "Достаточно ли" in service.reply.call_args.args[2]
    monkeypatch.setattr(workflow.time, "time", lambda: 100)
    service.publish(snapshot(stage="support"))
    assert service.post_once.call_args.args[1:3] == ("DIP-1", "dm")
    assert "http://mattermost/_redirect/pl/root" in service.post_once.call_args.args[3]
    assert service.post_once.call_args.kwargs["actor"] == "support"
    monkeypatch.setattr(workflow.time, "time", lambda: 200)
    service.post_once.reset_mock()
    service.publish(snapshot(stage="support"))
    service.post_once.assert_not_called()
    completed = state(
        created={"number": "DIP-2", "status": "To Do"}, escalation=True,
        outcomes={"DIP-1": "Preview, support отклонил закрытие"},
    )
    service.publish(snapshot(completed))
    assert [entry.args[1] for entry in service.reply.call_args_list[-3:]] == ["created", "escalation", "outcome"]
    assert service.post_once.call_args.args[1] == "escalation-support"
    service.finish_request.assert_called_once_with("root")


def test_publish_closure_while_other_tasks_await_support(service, monkeypatch):
    service.driver.channels.create_direct_message_channel.return_value = {"id": "dm"}
    sql(service).return_value.fetchone.return_value = None
    monkeypatch.setattr(workflow.time, "time", lambda: 100)
    values = state(
        pending={"DIP-2": "http://kaneo/task/2"},
        outcomes={"DIP-1": "Closed", "DIP-3": "не удалось закрыть"},
    )
    service.publish(snapshot(values, stage="support"))

    requester, support, approval = [
        entry.args[0] for entry in service.driver.posts.create_post.call_args_list
    ]
    assert requester["channel_id"] == "channel"
    assert requester["root_id"] == "root"
    assert support["channel_id"] == "dm"
    assert requester["message"] in support["message"]
    assert "DIP-1" in requester["message"] and "Closed" in requester["message"]
    assert "DIP-2" in approval["message"]

    sql(service).return_value.fetchone.return_value = ("message",)
    service.publish(snapshot(values, stage="support"))
    assert service.driver.posts.create_post.call_count == 3


def test_only_timely_human_replies_are_collected(service):
    service.driver.posts.get_thread.return_value = {"posts": {
        "reply": post(id="reply", message="detail", create_at=1200, file_ids=["a", "b"]),
        "bot": post(id="bot-post", user_id="bot"),
        "root": post(file_ids=["a"]),
        "late": post(id="late", create_at=1400),
        "file-only": post(id="attach", message="  ", create_at=1300, file_ids=["c"]),
    }}
    assert service.collect_thread("root", 1300) == {"message": "root message\n\ndetail", "file_ids": ["a", "b", "c"]}


def test_request_claim_and_graph_config(service):
    sql(service).return_value.fetchone.side_effect = [("root",), None]
    service.collect_thread = Mock(return_value={"message": "request", "file_ids": ["a"]})
    service.observability.workflow.return_value = MagicMock(
        **{"__enter__.return_value": {"callbacks": ["trace"]}},
    )
    service.publish = Mock()
    service.start_request(post(), 1300)
    service.start_request(post(), 1300)
    service.graph.invoke.assert_called_once()
    data, config = service.graph.invoke.call_args.args
    assert data["message"] == "request" and data["requester"] == "customer"
    assert data["file_ids"] == ["a"] and config == {
        "configurable": {"thread_id": "root"}, "callbacks": ["trace"],
    }
    assert service.graph.invoke.call_args.kwargs == {"durability": "sync"}
    service.publish.assert_called_once_with(service.graph.get_state.return_value)


@pytest.mark.parametrize("auth,saved", [(False, False), (True, False), (False, True)])
def test_request_failure_or_pending_delivery(service, auth, saved):
    sql(service).return_value.fetchone.return_value = ("root",)
    service.collect_thread = Mock(return_value={"message": "request"})
    auth_error = AuthenticationError("401", response=httpx.Response(401, request=httpx.Request("GET", "http://test")), body=None)
    service.invoke = Mock(side_effect=auth_error if auth else RuntimeError("error"))
    service.reply = Mock()
    service.graph.get_state.return_value = snapshot(state() if saved else {}, stage="user" if saved else None)
    service.start_request(post(), 1300)
    if saved:
        service.reply.assert_not_called()
    else:
        assert service.reply.call_args.args[1] == "error"
        assert ("API-ключ" in service.reply.call_args.args[2]) == auth
        assert sql(service).call_args.args[1] == ("root",)


@pytest.mark.parametrize("purpose,stage,at,matched,expected_phase", [
    ("user", "ask_user", 100, True, "requester-decision"),
    ("DIP-1", "support_vote", 100, True, "support-decision"),
    ("DIP-1", "support_vote", 200, True, None),
    ("DIP-2", "support_vote", 100, True, None),
    ("DIP-1", "support_vote", 100, False, None),
])
def test_only_linked_current_buttons_resume_graph(service, purpose, stage, at, matched, expected_phase):
    sql(service).return_value.fetchone.return_value = ("root", "card" if matched else "other")
    service.graph.get_state.return_value = snapshot(next_nodes=(stage,))
    service.invoke = Mock()
    service.vote({
        "context": {"thread_id": "root", "request_id": "root", "purpose": purpose, "yes": True},
        "post_id": "card",
    }, at)
    if expected_phase:
        assert service.invoke.call_args.kwargs["phase"] == expected_phase
        assert service.invoke.call_args.args[1].resume["yes"] is True
    else:
        service.invoke.assert_not_called()


def test_recover_times_out_or_republishes_saved_states(service, monkeypatch):
    monkeypatch.setattr(workflow.time, "time", lambda: 200)
    rows = [("root", "root"), ("ready", "root"), ("pending", "root"), ("crashed", "root"),
            ("stale", "different"), ("error", "root")]
    sql(service).return_value.fetchall.return_value = rows
    ready = snapshot()
    pending = snapshot(next_nodes=("ask_user",), stage="user")
    crashed = snapshot(next_nodes=("create",))
    service.graph.get_state.side_effect = [
        snapshot(next_nodes=("support_vote",), stage="support"), ready, pending, crashed, crashed,
        RuntimeError("invalid state"),
    ]
    service.invoke = Mock()
    service.publish = Mock()
    service.reply = Mock()
    service.finish_request = Mock()
    service.check_pending(recover=True)
    assert service.invoke.call_args.args[1].resume == {"timeout": True}
    assert service.publish.call_args_list == [call(ready), call(pending)]
    assert service.finish_request.call_args_list == [call("root"), call("different")]
    service.reply.assert_called_once()
    sql(service).side_effect = OperationalError()
    service.check_pending()


def test_worker_executes_jobs_and_performs_periodic_checks(service, monkeypatch):
    class EndWorker(BaseException):
        pass

    failed = Mock(side_effect=ValueError("job failed"))
    service.check_pending = Mock()
    service.jobs = Mock()
    service.jobs.get.side_effect = [Empty, (failed, ("arg",)), (service.check_pending, ()), EndWorker]
    monkeypatch.setattr(workflow.time, "monotonic", Mock(side_effect=[0, 0, 3, 3, 3]))
    with pytest.raises(EndWorker):
        service.work()
    failed.assert_called_once_with("arg")
    service.jobs.put.assert_called_once_with((service.check_pending, ()))
    assert service.check_pending.call_args_list == [call(recover=True), call(), call()]


@pytest.mark.parametrize("path,host,data,expected", [
    ("/elsewhere", "127.0.0.1", b"{}", 404),
    ("/actions", "192.0.2.10", b"{}", 403),
    ("/actions", "127.0.0.1", b"", 400),
    ("/actions", "127.0.0.1", b"{bad", 400),
    ("/actions", "127.0.0.1", b'{"ok": false}', 403),
    ("/actions", "127.0.0.1", b'{"ok": true}', 200),
])
def test_action_callback_validates_requests_without_listening(service, monkeypatch, path, host, data, expected):
    server = Mock()
    monkeypatch.setattr(workflow, "ThreadingHTTPServer", server)
    monkeypatch.setattr(workflow, "Thread", Mock())
    monkeypatch.setattr(workflow.socket, "getaddrinfo", lambda *_: [(None, None, None, None, ("127.0.0.1",))])
    service.accepts = lambda payload: payload["ok"]
    service.serve()
    handler_type = server.call_args.args[1]
    handler = handler_type.__new__(handler_type)
    handler.path = path
    handler.client_address = (host, 80)
    handler.headers = {"Content-Length": str(len(data))}
    handler.rfile, handler.wfile = io.BytesIO(data), io.BytesIO()
    handler.send_error, handler.send_response, handler.send_header, handler.end_headers = (Mock() for _ in range(4))
    handler.do_POST()
    if expected == 200:
        handler.send_response.assert_called_once_with(200)
        assert "ephemeral_text" in json.loads(handler.wfile.getvalue())
        job, args = service.jobs.get_nowait()
        assert job == service.vote and args[0] == {"ok": True}
    else:
        handler.send_error.assert_called_once_with(expected)
        assert service.jobs.empty()


def test_attachment_download_and_size_limits(monkeypatch):
    session = MagicMock(headers={})
    session.__enter__.return_value = session
    monkeypatch.setattr(attachments.requests, "Session", Mock(return_value=session))
    monkeypatch.setattr(attachments, "MAX_FILE_BYTES", 2)
    info, download = Mock(), MagicMock()
    download.__enter__.return_value = download
    download.iter_content.return_value = [b"a", b"b"]
    info.json.return_value = {"size": 2, "name": "file"}
    session.get.side_effect = [info, download]
    assert attachments.read_files(["id"], "http://mm", "key") == [
        {"filename": "file", "content_type": "application/octet-stream", "content_base64": "YWI="},
    ]
    assert session.headers["Authorization"] == "Bearer key"
    with pytest.raises(ValueError, match="приложить"):
        attachments.read_files(["id"] * 101, "http://mm", "key")
    info.json.return_value["size"] = 3
    session.get.side_effect = [info]
    with pytest.raises(ValueError, match="Размер каждого"):
        attachments.read_files(["id"], "http://mm", "key")
    info.json.return_value["size"] = 2
    download.iter_content.return_value = [b"abc"]
    session.get.side_effect = [info, download]
    with pytest.raises(ValueError, match="Максимальный размер"):
        attachments.read_files(["id"], "http://mm", "key")
