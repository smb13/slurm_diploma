import base64
import json
import subprocess
from contextlib import nullcontext
from unittest.mock import AsyncMock, Mock, call

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from mcp.types import CallToolResult, TextContent

from app.workflow import agents, context, graph


def screenshot(data, mime="image/png"):
    return {"filename": "screen.png", "content_type": mime,
            "content_base64": base64.b64encode(data).decode()}


def test_ocr_and_unique_valid_filenames(monkeypatch):
    process = Mock(side_effect=[Mock(stdout=b" receipt_1234567890123456. pdf\n"), Mock(stdout=b"")])
    monkeypatch.setattr(context.subprocess, "run", process)
    monkeypatch.setenv("OCR_LANG", "eng")
    assert context.screenshot_text([
        screenshot(b"plain", "text/plain"),
        screenshot(b"\x89PNG\r\n\x1a\n"),
        screenshot(b"\xff\xd8\xff", "image/jpeg"),
    ]) == "screen.png:\nreceipt_1234567890123456. pdf"
    assert process.call_args.args[0][-1] == "eng"
    text = "receipt_1234567890123456. pdf receipt_1234567890123456.pdf bad_12345678901234567.log"
    assert context.extract_filenames(text) == (["receipt_1234567890123456.pdf"], ["1234567890123456"])


def test_invalid_image_and_ocr_timeout(monkeypatch):
    with pytest.raises(ValueError, match="screen.png"):
        context.screenshot_text([screenshot(b"not an image")])
    monkeypatch.setattr(context.subprocess, "run", Mock(side_effect=subprocess.TimeoutExpired("ocr", 30)))
    with pytest.raises(RuntimeError, match="распознать"):
        context.screenshot_text([screenshot(b"\x89PNG\r\n\x1a\n")])


@pytest.fixture
def graph_run(monkeypatch):
    classifier = Mock()
    classifier.is_delivery_status.return_value = True
    kaneo = Mock()
    kaneo.search.return_value = [{"number": "DIP-1"}, {"number": "DIP-2"}]
    kaneo.advance.side_effect = lambda number: {"url": f"http://kaneo/{number}"}
    kaneo.close.return_value = {"status": "Closed"}
    kaneo.create.return_value = {"number": "DIP-3"}
    monkeypatch.setattr(graph, "screenshot_text", Mock(return_value="file_1234567890123456.txt"))
    compiled = graph.build_graph(
        InMemorySaver(), classifier, kaneo, Mock(return_value=[{"filename": "screenshot.png"}]),
        lambda thread: f"http://mattermost/{thread}", clock=lambda: 100,
    )
    config = {"configurable": {"thread_id": "thread"}}

    def run(value):
        compiled.invoke(value, config, durability="sync")
        return compiled.get_state(config)

    return run, classifier, kaneo


def initial(message="Нет квитанций"):
    return {"message": message, "file_ids": ["image"], "thread_id": "thread"}


def test_support_votes_are_independent(graph_run):
    run, classifier, kaneo = graph_run
    state = run(initial())
    assert state.next == ("ask_user",)
    classifier.is_delivery_status.assert_called_once_with("Нет квитанций", "file_1234567890123456.txt")
    kaneo.search.assert_called_once_with(["file_1234567890123456.txt"], ["1234567890123456"])
    state = run(Command(resume={"yes": True}))
    assert state.values["deadline"] == 700
    assert state.next == ("support_vote",)
    state = run(Command(resume={"number": "DIP-1", "yes": False}))
    kaneo.close.assert_not_called()
    assert set(state.values["pending"]) == {"DIP-2"}
    state = run(Command(resume={"number": "DIP-2", "yes": True}))
    kaneo.close.assert_called_once_with("DIP-2")
    assert not state.next and state.values["outcomes"]["DIP-2"] == "Closed"


@pytest.mark.parametrize("decision", ["requester-no", "timeout", "close-error", "advance-error"])
def test_workflow_declines_timeouts_and_errors(graph_run, decision):
    run, _, kaneo = graph_run
    if decision == "advance-error":
        kaneo.advance.side_effect = RuntimeError("unavailable")
    run(initial())
    state = run(Command(resume={"yes": decision != "requester-no"}))
    if decision == "requester-no":
        assert state.values["escalation"] and not state.next
        kaneo.advance.assert_not_called()
    elif decision == "advance-error":
        assert not state.next and len(state.values["outcomes"]) == 2
    elif decision == "timeout":
        state = run(Command(resume={"timeout": True}))
        assert not state.next and "истекло" in state.values["outcomes"]["DIP-1"]
        kaneo.close.assert_not_called()
    else:
        kaneo.close.side_effect = RuntimeError("status changed")
        state = run(Command(resume={"number": "DIP-1", "yes": True}))
        assert "не удалось закрыть" in state.values["outcomes"]["DIP-1"]


@pytest.mark.parametrize("delivery", [True, False])
def test_new_task_when_lookup_is_empty_or_not_requested(graph_run, delivery):
    run, classifier, kaneo = graph_run
    classifier.is_delivery_status.return_value = delivery
    kaneo.search.return_value = []
    state = run(initial(""))
    assert state.values["created"]["number"] == "DIP-3"
    assert state.values["escalation"]
    description, files = kaneo.create.call_args.args
    assert "Запрос со скриншотом" in description and "http://mattermost/thread" in description
    assert "Файлы с UID" in description and files == ["image"]
    assert kaneo.search.called == delivery


def test_llm_settings_and_classifier_are_stubbed(monkeypatch):
    for env in ("LLM_API_KEY", "OPENROUTER_API_KEY", "LLM_MODEL", "LLM_BASE_URL"):
        monkeypatch.delenv(env, raising=False)
    with pytest.raises(ValueError, match="API_KEY"):
        agents.make_llm()
    client = Mock()
    monkeypatch.setattr(agents, "ChatOpenAI", client)
    monkeypatch.setenv("OPENROUTER_API_KEY", " fallback ")
    assert agents.make_llm() is client.return_value
    assert client.call_args.kwargs["api_key"] == "fallback"
    monkeypatch.setenv("LLM_API_KEY", " primary ")
    agents.make_llm()
    assert client.call_args.kwargs["api_key"] == "primary"

    factory = Mock()
    factory.return_value.invoke.return_value = {"structured_response": agents.Classification(delivery_status=True)}
    monkeypatch.setattr(agents, "create_agent", factory)
    classifier = agents.Classifier(client.return_value)
    assert classifier.is_delivery_status("нет квитанции", "OCR") is True
    encoded = factory.return_value.invoke.call_args.args[0]["messages"][0].content
    assert json.loads(encoded) == {"message": "нет квитанции", "ocr": "OCR"}


@pytest.fixture
def kaneo_agent():
    model = Mock()

    def bind(_tools, *, tool_choice):
        bound = Mock()
        bound.invoke.return_value = Mock(tool_calls=[{
            "name": tool_choice, "args": {"title": " "} if tool_choice == "create_kaneo" else {},
        }])
        return bound

    model.bind_tools.side_effect = bind
    return agents.KaneoAgent(model, Mock(return_value=[]), Mock(span=Mock(return_value=nullcontext())))


def test_invalid_tool_reply_cannot_run_a_tool(kaneo_agent):
    kaneo_agent.model.bind_tools.side_effect = None
    kaneo_agent.model.bind_tools.return_value.invoke.return_value.tool_calls = [{"name": "unapproved", "args": {}}]
    capability = Mock()
    capability.name = "approved"
    with pytest.raises(RuntimeError, match="authorized"):
        kaneo_agent.execute(capability, "input")
    capability.invoke.assert_not_called()


def test_kaneo_agent_search_and_create_call_mcp_with_authorized_arguments(kaneo_agent, monkeypatch):
    transport = AsyncMock(side_effect=[
        CallToolResult(content=[], structuredContent={"tasks": [{"number": "DIP-1"}]}),
        CallToolResult(content=[], structuredContent={"number": "DIP-2"}),
    ])
    monkeypatch.setattr(agents, "call_tool", transport)
    assert kaneo_agent.search(["file.txt", "id"], ["id"]) == [{"number": "DIP-1"}]
    assert kaneo_agent.create("description", ["file"]) == {"number": "DIP-2"}
    assert transport.await_args_list == [
        call("search_tasks_by_filename", {"filename": "file.txt", "alternative_names": ["id"]}),
        call("create_task", {"title": "Запрос из Mattermost", "description": "description", "files": []}),
    ]


@pytest.mark.parametrize("result,message", [
    (CallToolResult(content=[], isError=True), "failed"),
    (CallToolResult(content=[TextContent(type="text", text="rejected")], isError=True), "rejected"),
    (CallToolResult(content=[]), "no structured"),
])
def test_mcp_error_results_are_not_success(kaneo_agent, monkeypatch, result, message):
    monkeypatch.setattr(agents, "call_tool", AsyncMock(return_value=result))
    with pytest.raises(RuntimeError, match=message):
        kaneo_agent.invoke_mcp("test")


def test_kaneo_agent_advances_sequentially_and_only_closes_from_review(kaneo_agent):
    columns = [
        {"name": name, "slug": slug, "position": pos}
        for pos, (name, slug) in enumerate([("To Do", "todo"), ("In Progress", "progress"),
                                          ("Preview", "review"), ("Closed", "closed")])
    ]
    workflow = {"columns": columns[::-1], "status_slug": "todo", "url": "http://kaneo/1"}
    kaneo_agent.invoke_mcp = Mock(return_value=workflow)
    assert kaneo_agent.advance("DIP-1")["url"] == "http://kaneo/1"
    assert kaneo_agent.invoke_mcp.call_args_list == [
        call("get_task_workflow", number="DIP-1"),
        call("transition_task", number="DIP-1", target="progress", expected_status="todo"),
        call("transition_task", number="DIP-1", target="review", expected_status="progress"),
    ]
    kaneo_agent.close("DIP-1")
    assert kaneo_agent.invoke_mcp.call_args == call(
        "transition_task", number="DIP-1", target="Closed", expected_status="review",
    )
    workflow["status_slug"] = "closed"
    with pytest.raises(RuntimeError, match="правее"):
        kaneo_agent.advance("DIP-1")
    workflow["columns"] = columns[:1]
    with pytest.raises(RuntimeError, match="Preview"):
        kaneo_agent.advance("DIP-1")
    with pytest.raises(RuntimeError, match="Preview"):
        kaneo_agent.close("DIP-1")
