import json
import logging
import time
from threading import Timer

from mattermostdriver import Driver
from websockets.exceptions import ConnectionClosed, WebSocketException
from websockets.sync.client import connect

from app.core.settings import MATTERMOST_TEAM, SUPPORT_CHANNEL, Settings
from app.mattermost.workflow import MattermostWorkflow, is_user_post

logger = logging.getLogger(__name__)


def dispatch_post(workflow, event, channel_id, wait_seconds):
    if event.get("event") != "posted":
        return

    post = json.loads(event["data"]["post"])
    if post["channel_id"] != channel_id or post.get("root_id") or not is_user_post(post, workflow.bot_id):
        return
    deadline = post["create_at"] + wait_seconds * 1000
    job = (workflow.start_request, (post, deadline))
    timer = Timer(max(0, deadline / 1000 - time.time()), workflow.jobs.put, args=(job,))
    timer.daemon = True
    timer.start()


def run_bot(settings: Settings, token: str):
    driver = Driver({**settings.mattermost_connection, "token": token})
    bot = driver.login()
    support = driver.users.get_user_by_username("support")
    channel = driver.channels.get_channel_by_name_and_team_name(MATTERMOST_TEAM, SUPPORT_CHANNEL)
    workflow = MattermostWorkflow(driver, token, bot["id"], support["id"], settings.mattermost_url)
    workflow.serve()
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
                    dispatch_post(workflow, event, channel["id"], settings.thread_wait_seconds)
        except (ConnectionClosed, OSError) as error:
            logger.warning("Mattermost WebSocket disconnected: %s", error)
        except WebSocketException as error:
            raise RuntimeError(f"Mattermost WebSocket failed: {error}") from None
        time.sleep(2)
