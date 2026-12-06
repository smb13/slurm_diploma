import io
import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, call
from urllib.error import HTTPError

import pytest
from mattermostdriver.exceptions import InvalidOrMissingParameters, NoAccessTokenProvided, ResourceNotFound
from requests import RequestException

from deploy.kaneo import setup as kaneo
from deploy.mattermost import init as mm


def test_mattermost_wait_retries_and_times_out(monkeypatch):
    driver = Mock()
    health = driver.system.check_system_health
    health.side_effect = [RequestException(), {"status": "STARTING"}, {"status": "OK"}]
    clock = Mock(side_effect=[0, 0, 2, 4, 0, 301])
    monkeypatch.setattr(mm.time, "monotonic", clock)
    sleep = Mock()
    monkeypatch.setattr(mm.time, "sleep", sleep)
    mm.wait_for_mattermost(driver)
    assert sleep.call_args_list == [call(2), call(2)]
    with pytest.raises(RuntimeError, match="five minutes"):
        mm.wait_for_mattermost(driver)


def test_bot_and_regular_user_are_created_or_validated(monkeypatch):
    driver = Mock()
    bots = Mock()
    bots.return_value.create_bot.return_value = {"user_id": "new-bot"}
    monkeypatch.setattr(mm, "Bots", bots)
    lookup = driver.users.get_user_by_username
    lookup.side_effect = ResourceNotFound("missing")
    assert mm.get_bot_id(driver, "bot") == "new-bot"
    driver.users.create_user.return_value = {"id": "new", "roles": "system_user", "email": "CUSTOMER@example.org"}
    assert mm.ensure_regular_user(driver, "customer", "customer@example.org", "pw") == "new"
    assert driver.users.create_user.call_args.args[0]["roles"] == "system_user"
    lookup.side_effect = None
    lookup.return_value = {"id": "old-bot", "is_bot": True}
    assert mm.get_bot_id(driver, "bot") == "old-bot"
    with pytest.raises(RuntimeError, match="regular"):
        mm.ensure_regular_user(driver, "customer", "customer@example.org", "pw")
    lookup.return_value = {"id": "inactive", "is_bot": True, "delete_at": 1}
    with pytest.raises(RuntimeError, match="active bot"):
        mm.get_bot_id(driver, "bot")
    lookup.return_value = {"id": "old", "roles": "system_user", "email": "wrong@example.org"}
    with pytest.raises(RuntimeError, match="different email"):
        mm.ensure_regular_user(driver, "customer", "customer@example.org", "pw")


@pytest.mark.parametrize("existing", [True, False])
def test_team_and_channel_add_only_missing_members(existing):
    driver = Mock()
    team, channel = {"id": "team-id"}, {"id": "channel-id"}
    driver.teams.create_team.return_value = team
    driver.channels.create_channel.return_value = channel
    if existing:
        driver.teams.get_team_by_name.return_value = team
        driver.channels.get_channel_by_name.return_value = channel
    else:
        driver.teams.get_team_by_name.side_effect = ResourceNotFound("missing")
        driver.channels.get_channel_by_name.side_effect = ResourceNotFound("missing")
    driver.teams.get_team_members_by_id.return_value = [{"user_id": "bot"}, {"user_id": "user", "delete_at": 1}]
    driver.channels.get_channel_members_by_ids.return_value = [{"user_id": "bot"}]
    assert mm.ensure_team_membership(driver, ["bot", "user"]) == "team-id"
    mm.ensure_support_channel(driver, "team-id", ["bot", "user"])
    driver.teams.add_user_to_team.assert_called_once_with("team-id", {"team_id": "team-id", "user_id": "user"})
    driver.channels.add_user.assert_called_once_with("channel-id", {"user_id": "user"})
    assert driver.teams.create_team.called != existing and driver.channels.create_channel.called != existing


def test_archived_team_and_channel_are_rejected():
    driver = Mock()
    driver.teams.get_team_by_name.return_value = driver.channels.get_channel_by_name.return_value = {"delete_at": 1}
    with pytest.raises(RuntimeError, match="archived"):
        mm.ensure_team_membership(driver, [])
    with pytest.raises(RuntimeError, match="archived"):
        mm.ensure_support_channel(driver, "team", [])


def test_bot_token_is_private_reused_replaced_and_cleans_up(settings, monkeypatch):
    driver = Mock()
    mint = driver.users.create_user_access_token
    mint.return_value = {"token": "fresh"}
    factory = Mock()
    monkeypatch.setattr(mm, "Driver", factory)
    path = settings.bot_token_file
    assert mm.get_bot_token(driver, {}, "bot", path) == "fresh"
    assert path.read_text() == "fresh\n" and path.stat().st_mode & 0o777 == 0o600
    factory.return_value.login.return_value = {"id": "bot"}
    assert mm.get_bot_token(driver, {}, "bot", path) == "fresh"
    mint.assert_called_once()
    factory.return_value.login.return_value = {"id": "other"}
    with pytest.raises(RuntimeError, match="another account"):
        mm.get_bot_token(driver, {}, "bot", path)
    factory.return_value.login.side_effect = NoAccessTokenProvided("expired")
    monkeypatch.setattr(mm.os, "replace", Mock(side_effect=OSError("disk error")))
    with pytest.raises(OSError, match="disk error"):
        mm.get_bot_token(driver, {}, "bot", path)
    assert list(path.parent.iterdir()) == [path]


@pytest.mark.parametrize("duplicate,message", [
    ({"bot_username": "Customer"}, "different usernames"),
    ({"admin_email": "SUPPORT@example.org"}, "different emails"),
])
def test_mattermost_initialization_rejects_duplicate_accounts(settings, duplicate, message):
    with pytest.raises(ValueError, match=message):
        mm.initialize_mattermost(replace(settings, **duplicate))


@pytest.mark.parametrize("admin_roles", ["system_user system_admin", "system_user"])
def test_mattermost_initialization_bootstraps_and_logs_out(settings, monkeypatch, admin_roles):
    driver = Mock()
    driver.login.side_effect = [
        InvalidOrMissingParameters("missing"), {"id": "admin", "roles": admin_roles},
    ]
    monkeypatch.setattr(mm, "Driver", Mock(return_value=driver))
    monkeypatch.setattr(mm, "wait_for_mattermost", Mock())
    regular = Mock(side_effect=["customer", "support"])
    monkeypatch.setattr(mm, "ensure_regular_user", regular)
    monkeypatch.setattr(mm, "get_bot_id", Mock(return_value="bot"))
    monkeypatch.setattr(mm, "ensure_team_membership", Mock(return_value="team"))
    join = Mock()
    monkeypatch.setattr(mm, "ensure_support_channel", join)
    monkeypatch.setattr(mm, "get_bot_token", Mock(return_value="token"))
    if admin_roles == "system_user":
        with pytest.raises(RuntimeError, match="administrator"):
            mm.initialize_mattermost(settings)
        join.assert_not_called()
    else:
        assert mm.initialize_mattermost(settings) == "token"
        join.assert_called_once_with(driver, "team", ["admin", "customer", "support", "bot"])
    driver.users.create_user.assert_called_once()
    driver.logout.assert_called_once()


def test_kaneo_bootstrap_http_request_formats_json_and_http_errors():
    client = Mock()
    from contextlib import nullcontext
    client.open.return_value = nullcontext(io.BytesIO(b'{"id":"one"}'))
    assert kaneo.request(client, "/status", body={"a": 1}, method="PUT") == {"id": "one"}
    outgoing = client.open.call_args.args[0]
    assert outgoing.method == "PUT" and json.loads(outgoing.data) == {"a": 1}
    assert outgoing.get_header("Origin") == kaneo.ORIGIN
    client.open.side_effect = HTTPError("http://kaneo", 401, "unauthorized", None, None)
    assert kaneo.request(client, "/me", allow_unauthorized=True) is None
    with pytest.raises(RuntimeError, match="GET /me returned HTTP 401"):
        kaneo.request(client, "/me")


def test_kaneo_default_columns_are_renamed_without_replacing_custom_columns(monkeypatch):
    request = Mock(return_value=[
        {"name": "In Review", "slug": "in-review", "id": "review"},
        {"name": "Closed", "slug": "custom", "id": "closed"},
    ])
    monkeypatch.setattr(kaneo, "request", request)
    kaneo.setup_workflow("admin", "project")
    assert request.call_args_list == [
        call("admin", "/column/project"),
        call("admin", "/column/review", method="PUT", body={"name": "Preview"}),
    ]


def test_seed_ids_are_found_in_paged_and_deferred_descriptions(monkeypatch):
    request = Mock(side_effect=[
        {"data": {"columns": [], "archivedTasks": [{"id": "deferred", "descriptionDeferred": True}],
                  "plannedTasks": []}, "pagination": {"totalPages": 2}},
        {"content": "<!-- slurm-diploma-seed: old -->"},
        {"data": {"columns": [{"tasks": [{"description": "<!-- slurm-diploma-seed: current -->"}]}],
                  "archivedTasks": [], "plannedTasks": []}, "pagination": {"totalPages": 2}},
    ])
    monkeypatch.setattr(kaneo, "request", request)
    assert kaneo.existing_seed_ids("member", "project") == {"old", "current"}


def test_seed_create_is_idempotent_and_includes_attachment_ids(monkeypatch):
    monkeypatch.setattr(kaneo, "RESOURCES", Path(__file__).resolve().parents[1] / "resources")
    monkeypatch.setattr(kaneo, "existing_seed_ids", Mock(return_value={"dip-test-01"}))
    request = Mock(return_value={"number": 43})
    monkeypatch.setattr(kaneo, "request", request)
    def stage(post, project, name, mime, content, public_api):
        assert project == "project" and mime == "text/plain" and content and public_api.endswith("/api")
        post("/stage", {"name": name})
        return name, f"attachment:{name}"

    monkeypatch.setattr(kaneo, "stage_attachment", stage)
    kaneo.seed_tasks("member", "project")
    created = [entry.kwargs["body"] for entry in request.call_args_list if entry.args[1] == "/task/project"]
    assert len(created) == 4 and [len(task["draftAssetIds"]) for task in created] == [1, 2, 0, 0]
    assert "dip-test-02" in created[0]["description"]
    assert created[0]["status"] == "in-progress"


def test_seed_rejects_attachment_path_outside_resources(monkeypatch, tmp_path):
    (tmp_path / "dip.csv").write_text("seed_id,title,description,status,attachments\na,T,D,to-do,../secret\n")
    monkeypatch.setattr(kaneo, "RESOURCES", tmp_path)
    monkeypatch.setattr(kaneo, "existing_seed_ids", Mock(return_value=set()))
    with pytest.raises(ValueError, match="Invalid seed attachment"):
        kaneo.seed_tasks("member", "project")


@pytest.mark.parametrize("fresh", [True, False])
def test_kaneo_setup_bootstraps_or_reuses_accounts(monkeypatch, tmp_path, fresh):
    key_path = tmp_path / "api-key"
    if not fresh:
        key_path.write_text("existing\n")
    monkeypatch.setattr(kaneo, "KEY_FILE", key_path)
    monkeypatch.setenv("KANEO_ADMIN_PASSWORD", "test-admin")
    monkeypatch.setenv("KANEO_MCP_PASSWORD", "test-member")
    monkeypatch.setattr(kaneo, "build_opener", Mock(side_effect=["admin", "member", "bare"]))
    membership = {"id": "ws", "slug": kaneo.WORKSPACE, "role": "member"}

    def remote(client, path, **kwargs):
        if path == "/auth/sign-in/email":
            return None if fresh else {"token": "old"}
        if path == "/auth/get-session":
            return {"user": {"role": "admin" if client == "admin" else "user", "id": client}}
        if path == "/workspace":
            return [] if fresh and client == "admin" else [membership]
        if path == "/auth/organization/create":
            return membership
        if path.startswith("/project?"):
            return [] if fresh else [{"slug": "DIP", "id": "project"}]
        if path == "/project":
            return {"id": "project"}
        if path == "/auth/organization/invite-member":
            return {"id": "invite"}
        if path == "/auth/api-key/create":
            return {"key": "new"}
        if path == "/user/me":
            return {"id": "member"}
        return {}

    request = Mock(side_effect=remote)
    monkeypatch.setattr(kaneo, "request", request)
    monkeypatch.setattr(kaneo, "setup_workflow", Mock())
    seed = Mock()
    monkeypatch.setattr(kaneo, "seed_tasks", seed)
    kaneo.setup()
    assert key_path.read_text() == ("new\n" if fresh else "existing\n")
    assert request.call_args.args[1] == ("/auth/api-key/create" if fresh else "/user/me")
    seed.assert_called_once_with("member", "project")
    assert any(entry.args[1] == "/auth/organization/accept-invitation" for entry in request.call_args_list) == fresh
