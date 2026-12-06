import os
import time
from tempfile import NamedTemporaryFile

from mattermostdriver import Driver
from mattermostdriver.endpoints.bots import Bots
from mattermostdriver.exceptions import (
    InvalidOrMissingParameters,
    NoAccessTokenProvided,
    ResourceNotFound,
)
from requests import RequestException

from app.core.settings import MATTERMOST_TEAM, SUPPORT_CHANNEL, Settings


def wait_for_mattermost(driver):
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        try:
            if driver.system.check_system_health()["status"] == "OK":
                return
        except RequestException:
            pass
        time.sleep(2)
    raise RuntimeError("Mattermost did not become ready within five minutes")


def get_bot_id(driver, username):
    try:
        user = driver.users.get_user_by_username(username)
    except ResourceNotFound:
        return Bots(driver.client).create_bot({"username": username})["user_id"]

    if not user.get("is_bot") or user.get("delete_at"):
        raise RuntimeError(f"Account {username} is not an active bot")
    return user["id"]


def ensure_regular_user(driver, username, email, password):
    try:
        user = driver.users.get_user_by_username(username)
    except ResourceNotFound:
        user = driver.users.create_user({
            "username": username,
            "email": email,
            "password": password,
            "roles": "system_user",
        })

    if user.get("is_bot") or user.get("delete_at") or user["roles"].split() != ["system_user"]:
        raise RuntimeError(f"Account {username} is not an active regular user")
    if user["email"].casefold() != email.casefold():
        raise RuntimeError(f"Account {username} has a different email than MM_{username.upper()}_EMAIL")
    return user["id"]


def ensure_team_membership(driver, user_ids):
    try:
        team = driver.teams.get_team_by_name(MATTERMOST_TEAM)
    except ResourceNotFound:
        team = driver.teams.create_team({
            "name": MATTERMOST_TEAM, "display_name": MATTERMOST_TEAM, "type": "I",
        })
    if team.get("delete_at"):
        raise RuntimeError("Mattermost team is archived")

    team_id = team["id"]
    active_members = {
        member["user_id"] for member in driver.teams.get_team_members_by_id(team_id, user_ids)
        if not member.get("delete_at")
    }
    for user_id in user_ids:
        if user_id not in active_members:
            driver.teams.add_user_to_team(team_id, {"team_id": team_id, "user_id": user_id})
    return team_id


def ensure_support_channel(driver, team_id, user_ids):
    try:
        channel = driver.channels.get_channel_by_name(team_id, SUPPORT_CHANNEL)
    except ResourceNotFound:
        channel = driver.channels.create_channel({
            "team_id": team_id, "name": SUPPORT_CHANNEL, "display_name": "Support Channel", "type": "O",
        })
    if channel.get("delete_at"):
        raise RuntimeError(f"Mattermost channel {SUPPORT_CHANNEL} is archived")

    channel_id = channel["id"]
    members = {
        member["user_id"] for member in driver.channels.get_channel_members_by_ids(channel_id, user_ids)
    }
    for user_id in user_ids:
        if user_id not in members:
            driver.channels.add_user(channel_id, {"user_id": user_id})


def get_bot_token(driver, connection, bot_id, token_file):
    token_file.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    try:
        token = token_file.read_text().strip()
    except FileNotFoundError:
        token = ""

    if token:
        bot_driver = Driver({**connection, "token": token})
        try:
            bot = bot_driver.login()
        except NoAccessTokenProvided:
            pass
        else:
            if bot["id"] != bot_id:
                raise RuntimeError("Saved Mattermost token belongs to another account")
            return token

    token_data = driver.users.create_user_access_token(
        bot_id, {"description": "slurm-diploma application"}
    )
    token = token_data["token"]

    # Replace the file atomically and keep the mode 0600 set by NamedTemporaryFile.
    temp_path = None
    try:
        with NamedTemporaryFile(mode="w", dir=token_file.parent, delete=False) as file:
            temp_path = file.name
            file.write(f"{token}\n")
        os.replace(temp_path, token_file)
    finally:
        if temp_path and os.path.exists(temp_path):
            os.unlink(temp_path)
    return token


def initialize_mattermost(settings: Settings) -> str:
    regular_users = (
        ("customer", settings.customer_email, settings.customer_password),
        ("support", settings.support_email, settings.support_password),
    )
    usernames = (settings.admin_username, settings.bot_username, *(name for name, _, _ in regular_users))
    if len({name.casefold() for name in usernames}) != len(usernames):
        raise ValueError("Mattermost accounts must have different usernames")
    emails = (settings.admin_email, settings.customer_email, settings.support_email)
    if len({email.casefold() for email in emails}) != len(emails):
        raise ValueError("Administrator, customer, and support must have different emails")

    connection = settings.mattermost_connection
    driver = Driver({
        **connection,
        "login_id": settings.admin_username,
        "password": settings.admin_password,
    })
    wait_for_mattermost(driver)

    try:
        admin = driver.login()
    except (InvalidOrMissingParameters, NoAccessTokenProvided):
        # Mattermost permits signup without an invitation for the first account.
        driver.users.create_user({
            "username": settings.admin_username,
            "email": settings.admin_email,
            "password": settings.admin_password,
        })
        admin = driver.login()

    try:
        if "system_admin" not in admin["roles"].split():
            raise RuntimeError(f"Account {settings.admin_username} is not a system administrator")
        user_ids = [ensure_regular_user(driver, *user) for user in regular_users]
        bot_id = get_bot_id(driver, settings.bot_username)
        members = [admin["id"], *user_ids, bot_id]
        team_id = ensure_team_membership(driver, members)
        ensure_support_channel(driver, team_id, members)
        token = get_bot_token(driver, connection, bot_id, settings.bot_token_file)
    finally:
        driver.logout()

    print(f"Mattermost channel ready: {MATTERMOST_TEAM}/{SUPPORT_CHANNEL} ({', '.join(usernames)})")
    return token
