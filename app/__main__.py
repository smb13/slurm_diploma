import logging

from requests import RequestException

from app.core.settings import Settings
from app.mattermost.bot import run_bot
from deploy.mattermost.init import initialize_mattermost


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    settings = Settings.from_env()
    token = initialize_mattermost(settings)
    run_bot(settings, token)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RequestException, RuntimeError, ValueError) as error:
        raise SystemExit(f"Application startup failed: {error}") from None
