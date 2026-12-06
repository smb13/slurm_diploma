import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    mattermost_host: str
    mattermost_scheme: str
    mattermost_port: int
    admin_username: str
    admin_email: str
    admin_password: str = field(repr=False)
    bot_username: str
    bot_token_file: Path

    @property
    def mattermost_connection(self):
        return {
            "url": self.mattermost_host,
            "scheme": self.mattermost_scheme,
            "port": self.mattermost_port,
            "request_timeout": 5,
        }

    @classmethod
    def from_env(cls):
        load_dotenv(PROJECT_ROOT / ".env")
        password = os.environ.get("MM_ADMIN_PASSWORD")
        if not password:
            raise ValueError("Set MM_ADMIN_PASSWORD in .env or in the environment")

        token_file = Path(os.environ.get("MM_BOT_TOKEN_FILE", ".secrets/mattermost-bot-token"))
        return cls(
            mattermost_host=os.environ.get("MM_HOST", "localhost"),
            mattermost_scheme=os.environ.get("MM_SCHEME", "http"),
            mattermost_port=int(os.environ.get("MM_PORT", "8065")),
            admin_username=os.environ.get("MM_ADMIN_USERNAME", "admin"),
            admin_email=os.environ.get("MM_ADMIN_EMAIL", "admin@example.org"),
            admin_password=password,
            bot_username=os.environ.get("MM_BOT_USERNAME", "diploma-bot"),
            bot_token_file=PROJECT_ROOT / token_file,
        )
