import json
import logging
import re
import time

from mattermostdriver import Driver
from websockets.exceptions import ConnectionClosed, WebSocketException
from websockets.sync.client import connect

from app.core.settings import Settings
from app.mattermost.workflow import MattermostWorkflow

logger = logging.getLogger(__name__)


def dispatch_post(workflow, event, bot_id, mention):
    if event.get("event") != "posted":
        return

    data = event["data"]
    post = json.loads(data["post"])
    if post["user_id"] == bot_id or post.get("type"):
        return
    if data.get("channel_type") != "D" and not mention.search(post["message"]):
        return

    message = mention.sub("", post["message"], count=1).strip()
    if message or post.get("file_ids"):
        workflow.jobs.put((workflow.start_request, (post, message)))


def run_bot(settings: Settings, token: str):
    driver = Driver({**settings.mattermost_connection, "token": token})
    bot = driver.login()
    support = driver.users.get_user_by_username("support")
    workflow = MattermostWorkflow(driver, token, bot["id"], support["id"], settings.mattermost_url)
    workflow.serve()
    mention = re.compile(
        rf"(?<![\w@])@{re.escape(bot['username'])}(?![\w-]|\.\w)", re.IGNORECASE
    )
    scheme = "wss" if settings.mattermost_scheme == "https" else "ws"
    url = f"{scheme}://{settings.mattermost_host}:{settings.mattermost_port}/api/v4/websocket"
    headers = {"Authorization": f"Bearer {token}"}

    while True:
        try:
            with connect(url, additional_headers=headers, open_timeout=10) as socket:
                for message in socket:
                    event = json.loads(message)
                    if event.get("event") == "hello":
                        logger.info("Mattermost bot @%s is listening", bot["username"])
                    dispatch_post(workflow, event, bot["id"], mention)
        except (ConnectionClosed, OSError) as error:
            logger.warning("Mattermost WebSocket disconnected: %s", error)
        except WebSocketException as error:
            raise RuntimeError(f"Mattermost WebSocket failed: {error}") from None
        time.sleep(2)
