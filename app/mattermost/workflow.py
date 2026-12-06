import hmac
import json
import logging
import os
import socket
import sqlite3
import time
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty, Queue
from threading import Thread

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from openai import AuthenticationError

from app.mattermost.attachments import read_files
from app.workflow.agents import Classifier, KaneoAgent, make_llm
from app.workflow.graph import build_graph

logger = logging.getLogger(__name__)


def is_user_post(post, bot_id):
    return (
        post["user_id"] != bot_id and not post.get("type") and not post.get("delete_at")
        and (post.get("props") or {}).get("from_bot") not in (True, "true")
    )


class MattermostWorkflow:
    def __init__(self, driver, token, bot_id, support_id, base_url):
        self.driver = driver
        self.bot_id = bot_id
        self.support_id = support_id
        self.key = token.encode()
        self.public_url = os.getenv("MM_PUBLIC_URL", base_url).rstrip("/")
        self.callback_url = os.getenv("MM_ACTION_URL", "http://localhost:8080/actions")
        self.trusted_host = os.getenv("MM_ACTION_TRUSTED_HOST", "localhost")
        self.jobs = Queue()
        path = Path(os.getenv("WORKFLOW_DB", ".secrets/support-workflow.sqlite3"))
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.database = sqlite3.connect(path, check_same_thread=False)
        self.records = sqlite3.connect(path, check_same_thread=False)
        self.records.executescript("""
            CREATE TABLE IF NOT EXISTS workflow_requests (
                thread_id TEXT NOT NULL, request_id TEXT PRIMARY KEY, active INTEGER NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS active_workflow_thread
                ON workflow_requests(thread_id) WHERE active = 1;
            CREATE TABLE IF NOT EXISTS workflow_posts (
                request_id TEXT NOT NULL, purpose TEXT NOT NULL, post_id TEXT NOT NULL,
                PRIMARY KEY(request_id, purpose)
            );
        """)
        load_files = partial(read_files, base_url=base_url, token=token)
        model = make_llm()
        self.graph = build_graph(
            SqliteSaver(self.database), Classifier(model), KaneoAgent(model, load_files),
            load_files, self.thread_url,
        )

    def thread_url(self, thread_id):
        return f"{self.public_url}/_redirect/pl/{thread_id}"

    def signature(self, context):
        data = json.dumps(context, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        return hmac.digest(self.key, data, "sha256").hex()

    def buttons(self, state, purpose, actor):
        actions = []
        for label, yes in (("Да", True), ("Нет", False)):
            context = {
                "thread_id": state["thread_id"], "request_id": state["request_id"],
                "purpose": purpose, "actor": actor, "yes": yes,
            }
            actions.append({
                "id": "yes" if yes else "no", "type": "button", "name": label,
                "integration": {"url": self.callback_url, "context": {
                    **context, "signature": self.signature(context),
                }},
            })
        return {"attachments": [{"actions": actions}]}

    def post_once(self, state, purpose, channel, message, *, root=None, actor=None):
        request_id = state["request_id"]
        row = self.records.execute(
            "SELECT post_id FROM workflow_posts WHERE request_id = ? AND purpose = ?",
            (request_id, purpose),
        ).fetchone()
        if row:
            return
        post = {"channel_id": channel, "message": message}
        if root:
            post["root_id"] = root
        if actor:
            post["props"] = self.buttons(state, purpose, actor)
        result = self.driver.posts.create_post(post)
        with self.records:
            self.records.execute(
                "INSERT INTO workflow_posts VALUES (?, ?, ?)", (request_id, purpose, result["id"]),
            )

    def reply(self, state, purpose, message, *, actor=None):
        self.post_once(
            state, purpose, state["channel_id"], message, root=state["thread_id"], actor=actor,
        )

    def support_direct_channel(self):
        return self.driver.channels.create_direct_message_channel([self.bot_id, self.support_id])["id"]

    def publish(self, snapshot):
        state = snapshot.values
        thread_url = self.thread_url(state["thread_id"])
        interrupt = next((item.value for task in snapshot.tasks for item in task.interrupts), None)
        if interrupt and interrupt["stage"] == "user":
            tasks = "\n".join(f"- {task['number']} — {task['status']}" for task in state["tasks"])
            self.reply(
                state, "user", f"{tasks}\n\nДостаточно ли этой информации? (Да/Нет)",
                actor=state["requester"],
            )
            return
        if interrupt and interrupt["stage"] == "support":
            if time.time() >= state["deadline"]:
                return
            channel = self.support_direct_channel()
            for number, task_url in state["pending"].items():
                self.post_once(
                    state, number, channel,
                    f"@support, разрешаете закрыть [{number}]({task_url})? "
                    f"[Ветка Mattermost]({thread_url}). Таймаут согласования — 10 минут.",
                    actor=self.support_id,
                )
            return
        if state["created"]:
            task = state["created"]
            self.reply(state, "created", f"Создана задача **{task['number']}** — {task['status']}.")
        if state["escalation"]:
            self.reply(state, "escalation", "Зову коллегу")
            task = state["created"]
            reference = f"Создана задача **{task['number']}**.\n\n" if task else ""
            self.post_once(
                state, "escalation-support", self.support_direct_channel(),
                f"@support, нужна помощь. [Ветка Mattermost]({thread_url}).\n\n"
                f"{reference}Сообщение пользователя:\n{state['message']}",
            )
        if state["outcomes"]:
            outcomes = "\n".join(f"- {number} — {status}" for number, status in state["outcomes"].items())
            self.reply(state, "outcome", f"Результат согласования\n\n{outcomes}")
        with self.records:
            self.records.execute(
                "UPDATE workflow_requests SET active = 0 WHERE request_id = ?", (state["request_id"],),
            )

    @staticmethod
    def config(thread_id):
        return {"configurable": {"thread_id": thread_id}}

    def invoke(self, thread_id, value):
        config = self.config(thread_id)
        self.graph.invoke(value, config, durability="sync")
        self.publish(self.graph.get_state(config))

    def collect_thread(self, thread_id, deadline):
        thread = self.driver.posts.get_thread(thread_id)
        posts = sorted(
            (post for post in thread["posts"].values()
             if post["create_at"] <= deadline and is_user_post(post, self.bot_id)),
            key=lambda post: (post["id"] != thread_id, post["create_at"], post["id"]),
        )
        return {
            "message": "\n\n".join(post["message"].strip() for post in posts if post["message"].strip()),
            "file_ids": list(dict.fromkeys(file_id for post in posts for file_id in post.get("file_ids") or [])),
        }

    def start_request(self, post, deadline):
        thread_id = request_id = post["id"]
        current = self.records.execute(
            "SELECT 1 FROM workflow_requests WHERE request_id = ? OR (thread_id = ? AND active = 1)",
            (request_id, thread_id),
        ).fetchone()
        if current:
            return
        with self.records:
            self.records.execute(
                "INSERT INTO workflow_requests VALUES (?, ?, 1)", (thread_id, request_id),
            )
        initial = {
            "request_id": request_id, "thread_id": thread_id, "channel_id": post["channel_id"],
            "requester": post["user_id"], "message": "", "file_ids": [],
            "ocr": "", "filenames": [], "uids": [], "lookup": False, "tasks": [], "created": {},
            "escalation": False, "sufficient": False, "pending": {}, "outcomes": {}, "deadline": 0.0,
        }
        try:
            initial.update(self.collect_thread(thread_id, deadline))
            self.invoke(thread_id, initial)
        except Exception as error:
            if isinstance(error, AuthenticationError):
                logger.error("LLM rejected the API key (HTTP 401). Check OPENROUTER_API_KEY or LLM_API_KEY.")
                message = "Не удалось подключиться к модели. Администратору нужно проверить API-ключ."
            else:
                logger.exception("Workflow failed for Mattermost post %s", request_id)
                message = "Не удалось обработать запрос. Проверьте Kaneo перед повтором."
            snapshot = self.graph.get_state(self.config(thread_id))
            if snapshot.values.get("request_id") == request_id and (
                not snapshot.next or any(task.interrupts for task in snapshot.tasks)
            ):
                # The graph reached a checkpoint. Retry delivery without rerunning its operations.
                return
            with self.records:
                self.records.execute(
                    "UPDATE workflow_requests SET active = 0 WHERE request_id = ?", (request_id,),
                )
            self.reply(initial, "error", message)

    def vote(self, payload, received_at):
        context = payload["context"]
        thread_id = context["thread_id"]
        purpose = context["purpose"]
        row = self.records.execute(
            """SELECT w.request_id, p.post_id
               FROM workflow_requests w JOIN workflow_posts p ON p.request_id = w.request_id
               WHERE w.thread_id = ? AND w.active = 1 AND p.purpose = ?""",
            (thread_id, purpose),
        ).fetchone()
        if row != (context["request_id"], payload.get("post_id")):
            return
        snapshot = self.graph.get_state(self.config(thread_id))
        if purpose == "user" and snapshot.next == ("ask_user",):
            self.invoke(thread_id, Command(resume={"yes": context["yes"]}))
        elif (snapshot.next == ("support_vote",) and purpose in snapshot.values["pending"]
              and received_at < snapshot.values["deadline"]):
            self.invoke(thread_id, Command(resume={"number": purpose, "yes": context["yes"]}))

    def check_pending(self, *, recover=False):
        for thread_id, request_id in self.records.execute(
            "SELECT thread_id, request_id FROM workflow_requests WHERE active = 1"
        ).fetchall():
            try:
                snapshot = self.graph.get_state(self.config(thread_id))
                is_current = snapshot.values.get("request_id") == request_id
                if is_current and snapshot.next == ("support_vote",) and time.time() >= snapshot.values["deadline"]:
                    self.invoke(thread_id, Command(resume={"timeout": True}))
                elif is_current and not snapshot.next:
                    self.publish(snapshot)
                elif is_current and any(task.interrupts for task in snapshot.tasks):
                    self.publish(snapshot)
                elif recover:
                    # An interrupted external operation may have completed before shutdown.
                    with self.records:
                        self.records.execute(
                            "UPDATE workflow_requests SET active = 0 WHERE request_id = ?", (request_id,),
                        )
                    if is_current:
                        self.reply(snapshot.values, "error", "Обработка прервалась. Проверьте Kaneo перед повтором.")
            except Exception:
                logger.exception("Could not reconcile Mattermost workflow %s", thread_id)

    def work(self):
        self.check_pending(recover=True)
        next_check = time.monotonic() + 2
        queued_check = False
        while True:
            try:
                fn, args = self.jobs.get(timeout=2)
            except Empty:
                self.check_pending()
                next_check = time.monotonic() + 2
                continue
            try:
                fn(*args)
            except Exception:
                logger.exception("Could not process Mattermost workflow event")
            if fn == self.check_pending:
                queued_check = False
                next_check = time.monotonic() + 2
            if not queued_check and time.monotonic() >= next_check:
                self.jobs.put((self.check_pending, ()))
                queued_check = True

    def accepts(self, payload):
        context = dict(payload["context"])
        sig = context.pop("signature")
        return (
            payload["user_id"] == context["actor"] and isinstance(context["yes"], bool)
            and hmac.compare_digest(sig, self.signature(context))
        )

    def serve(self):
        workflow = self

        class Actions(BaseHTTPRequestHandler):
            def do_POST(self):
                if self.path != "/actions":
                    self.send_error(404)
                    return
                try:
                    trusted_ips = {item[4][0] for item in socket.getaddrinfo(workflow.trusted_host, None)}
                    if self.client_address[0] not in trusted_ips:
                        self.send_error(403)
                        return
                    size = int(self.headers.get("Content-Length", 0))
                    if not 0 < size <= 16384:
                        self.send_error(400)
                        return
                    payload = json.loads(self.rfile.read(size))
                    if not workflow.accepts(payload):
                        self.send_error(403)
                        return
                except (KeyError, ValueError, TypeError, OSError):
                    self.send_error(400)
                    return
                workflow.jobs.put((workflow.vote, (payload, time.time())))
                response = json.dumps({"ephemeral_text": "Ответ передан на обработку."}, ensure_ascii=False).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

            def log_message(self, fmt, *args):
                logger.debug(fmt, *args)

        port = int(os.getenv("MM_ACTION_PORT", "8080"))
        server = ThreadingHTTPServer((os.getenv("MM_ACTION_BIND", "127.0.0.1"), port), Actions)
        Thread(target=self.work, name="mattermost-workflow", daemon=True).start()
        Thread(target=server.serve_forever, name="mattermost-actions", daemon=True).start()
