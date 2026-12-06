import logging
import signal

from requests import RequestException

from app.core.settings import Settings
from app.mattermost.bot import run_bot
from deploy.mattermost.init import initialize_mattermost


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    settings = Settings.from_env()
    token = initialize_mattermost(settings)
    run_bot(settings, token)


def stop_app(_signum, _frame):
    raise SystemExit(0)


if __name__ == "__main__":
    # Exit through Python's atexit handlers so the tracing SDK can drain its buffer.
    signal.signal(signal.SIGTERM, stop_app)
    try:
        main()
    except (OSError, RequestException, RuntimeError, ValueError) as error:
        raise SystemExit(f"Application startup failed: {error}") from None
