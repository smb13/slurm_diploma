import os
from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MATTERMOST_TEAM = "team"
SUPPORT_CHANNEL = "support-channel"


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
    customer_email: str
    customer_password: str = field(repr=False)
    support_email: str
    support_password: str = field(repr=False)
    thread_wait_seconds: float = 5.0

    @property
    def mattermost_connection(self):
        return {
            "url": self.mattermost_host,
            "scheme": self.mattermost_scheme,
            "port": self.mattermost_port,
            "request_timeout": 5,
        }

    @property
    def mattermost_url(self):
        return f"{self.mattermost_scheme}://{self.mattermost_host}:{self.mattermost_port}"

    @classmethod
    def from_env(cls):
        load_dotenv(PROJECT_ROOT / ".env")
        password = os.environ.get("MM_ADMIN_PASSWORD")
        if not password:
            raise ValueError("Set MM_ADMIN_PASSWORD in .env or in the environment")

        customer_email = os.environ.get("MM_CUSTOMER_EMAIL", "").strip()
        customer_password = os.environ.get("MM_CUSTOMER_PASSWORD")
        if not customer_email or not customer_password:
            raise ValueError("Set MM_CUSTOMER_EMAIL and MM_CUSTOMER_PASSWORD in .env or in the environment")

        support_email = os.environ.get("MM_SUPPORT_EMAIL", "").strip()
        support_password = os.environ.get("MM_SUPPORT_PASSWORD")
        if not support_email or not support_password:
            raise ValueError("Set MM_SUPPORT_EMAIL and MM_SUPPORT_PASSWORD in .env or in the environment")

        token_file = Path(os.environ.get("MM_BOT_TOKEN_FILE", ".secrets/mattermost-bot-token"))
        thread_wait_seconds = float(os.environ.get("MM_THREAD_WAIT_SECONDS", "5"))
        if not isfinite(thread_wait_seconds) or thread_wait_seconds < 0:
            raise ValueError("MM_THREAD_WAIT_SECONDS must be a finite non-negative number")
        return cls(
            mattermost_host=os.environ.get("MM_HOST", "localhost"),
            mattermost_scheme=os.environ.get("MM_SCHEME", "http"),
            mattermost_port=int(os.environ.get("MM_PORT", "8065")),
            admin_username=os.environ.get("MM_ADMIN_USERNAME", "admin"),
            admin_email=os.environ.get("MM_ADMIN_EMAIL", "admin@example.org"),
            admin_password=password,
            bot_username=os.environ.get("MM_BOT_USERNAME", "diploma-bot"),
            bot_token_file=PROJECT_ROOT / token_file,
            customer_email=customer_email,
            customer_password=customer_password,
            support_email=support_email,
            support_password=support_password,
            thread_wait_seconds=thread_wait_seconds,
        )
