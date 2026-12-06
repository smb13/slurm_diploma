import json
import logging
import re
import time

from mattermostdriver import Driver
from mattermostdriver.exceptions import HTTPError
from requests import RequestException
from websockets.exceptions import ConnectionClosed, WebSocketException
from websockets.sync.client import connect

from app.core.settings import Settings
from app.mattermost.commands import command_reply

logger = logging.getLogger(__name__)


def reply_to_post(driver, event, bot_id, mention, base_url, token):
    if event.get("event") != "posted":
        return

    data = event["data"]
    post = json.loads(data["post"])
    if post["user_id"] == bot_id or post.get("type"):
        return
    if data.get("channel_type") != "D" and not mention.search(post["message"]):
        return

    thread_id = post.get("root_id") or post["id"]
    try:
        message = command_reply(
            mention.sub("", post["message"], count=1), post.get("file_ids") or [], base_url, token,
        )
    except ValueError as error:
        message = str(error)
    except (OSError, RequestException, RuntimeError, ExceptionGroup):
        logger.exception("Could not run Kaneo command for Mattermost post %s", post["id"])
        message = "Ошибка при обращении к Kaneo. Если операция изменяла задачу, проверьте её перед повтором."

    try:
        driver.posts.create_post({
            "channel_id": post["channel_id"],
            "root_id": thread_id,
            "message": message,
        })
    except (HTTPError, RequestException) as error:
        logger.warning("Could not reply to Mattermost post %s: %s", post["id"], error)


def run_bot(settings: Settings, token: str):
    driver = Driver({**settings.mattermost_connection, "token": token})
    bot = driver.login()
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
                    reply_to_post(driver, event, bot["id"], mention, settings.mattermost_url, token)
        except (ConnectionClosed, OSError) as error:
            logger.warning("Mattermost WebSocket disconnected: %s", error)
        except WebSocketException as error:
            raise RuntimeError(f"Mattermost WebSocket failed: {error}") from None
        time.sleep(2)
