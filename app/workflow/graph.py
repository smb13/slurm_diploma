import logging
import time
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from app.workflow.context import extract_filenames, screenshot_text

logger = logging.getLogger(__name__)
APPROVAL_SECONDS = 600


class RequestState(TypedDict, total=False):
    request_id: str
    thread_id: str
    channel_id: str
    requester: str
    file_ids: list[str]
    message: str
    ocr: str
    filenames: list[str]
    uids: list[str]
    lookup: bool
    tasks: list[dict]
    created: dict
    escalation: bool
    sufficient: bool
    pending: dict[str, str]
    outcomes: dict[str, str]
    deadline: float


def build_graph(checkpointer, classifier, kaneo, load_files, thread_url, clock=time.time):
    def collect(state):
        files = load_files(state["file_ids"])
        ocr = screenshot_text(files)
        context = "\n".join([state["message"], ocr, *(file["filename"] for file in files)])
        filenames, uids = extract_filenames(context)
        return {"ocr": ocr, "filenames": filenames, "uids": uids}

    def classify(state):
        delivery_status = classifier.is_delivery_status(state["message"], state["ocr"])
        return {"lookup": bool(state["filenames"]) and delivery_status}

    def search(state):
        return {"tasks": kaneo.search(state["filenames"], state["uids"])}

    def create(state):
        description = [state["message"] or "Запрос со скриншотом из Mattermost"]
        if state["ocr"]:
            description.append(f"Текст со скриншотов:\n{state['ocr']}")
        if state["filenames"]:
            description.append("Файлы с UID:\n" + "\n".join(state["filenames"]))
        description.append(f"Исходное обсуждение: {thread_url(state['thread_id'])}")
        return {"created": kaneo.create("\n\n".join(description), state["file_ids"])}

    def escalate(_state):
        return {"escalation": True}

    def ask_user(_state):
        return {"sufficient": interrupt({"stage": "user"})["yes"]}

    def advance(state):
        pending, outcomes = {}, {}
        for task in state["tasks"]:
            number = task["number"]
            try:
                pending[number] = kaneo.advance(number)["url"]
            except Exception:
                logger.warning("Cannot move %s to Preview", number, exc_info=True)
                outcomes[number] = "не удалось перевести в Preview"
        return {"pending": pending, "outcomes": outcomes, "deadline": clock() + APPROVAL_SECONDS}

    def support_vote(state):
        vote = interrupt({"stage": "support", "deadline": state["deadline"]})
        pending, outcomes = dict(state["pending"]), dict(state["outcomes"])
        if vote.get("timeout"):
            outcomes.update({number: "Preview, время согласования истекло" for number in pending})
            return {"pending": {}, "outcomes": outcomes}
        number = vote["number"]
        pending.pop(number)
        if vote["yes"]:
            try:
                outcomes[number] = kaneo.close(number)["status"]
            except Exception:
                logger.warning("Cannot close %s", number, exc_info=True)
                outcomes[number] = "не удалось закрыть, проверьте текущий статус в Kaneo"
        else:
            outcomes[number] = "Preview, support отклонил закрытие"
        return {"pending": pending, "outcomes": outcomes}

    graph = StateGraph(RequestState)
    for node in (collect, classify, search, create, escalate, ask_user, advance, support_vote):
        graph.add_node(node.__name__, node)
    graph.add_edge(START, "collect")
    graph.add_edge("collect", "classify")
    graph.add_conditional_edges("classify", lambda s: "search" if s["lookup"] else "create", ["search", "create"])
    graph.add_conditional_edges("search", lambda s: "ask_user" if s["tasks"] else "create", ["ask_user", "create"])
    graph.add_edge("create", "escalate")
    graph.add_edge("escalate", END)
    graph.add_conditional_edges("ask_user", lambda s: "advance" if s["sufficient"] else "escalate", ["advance", "escalate"])
    for node in ("advance", "support_vote"):
        graph.add_conditional_edges(node, lambda s: "support_vote" if s["pending"] else END, ["support_vote", END])
    return graph.compile(checkpointer=checkpointer)
