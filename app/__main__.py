from requests import RequestException

from app.core.settings import Settings
from app.mattermost.init import initialize_mattermost


def main():
    settings = Settings.from_env()
    # The returned token is available to application code after startup.
    return initialize_mattermost(settings)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RequestException, RuntimeError, ValueError) as error:
        raise SystemExit(f"Application startup failed: {error}") from None
