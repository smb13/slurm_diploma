import os
import runpy
import sqlite3
from contextlib import closing, nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call, patch

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from app.core import observability, settings
from app.workflow import migrate_sqlite, storage

CREDENTIALS = {
    "MM_ADMIN_PASSWORD": "test-admin",
    "MM_CUSTOMER_EMAIL": "customer@example.org",
    "MM_CUSTOMER_PASSWORD": "test-customer",
    "MM_SUPPORT_EMAIL": "support@example.org",
    "MM_SUPPORT_PASSWORD": "test-support",
}


@pytest.mark.parametrize("removed,message", [
    ("MM_ADMIN_PASSWORD", "MM_ADMIN_PASSWORD"),
    ("MM_CUSTOMER_EMAIL", "MM_CUSTOMER_EMAIL"),
    ("MM_CUSTOMER_PASSWORD", "MM_CUSTOMER_PASSWORD"),
    ("MM_SUPPORT_EMAIL", "MM_SUPPORT_EMAIL"),
    ("MM_SUPPORT_PASSWORD", "MM_SUPPORT_PASSWORD"),
])
def test_required_credentials(monkeypatch, removed, message):
    monkeypatch.setattr(settings, "load_dotenv", Mock())
    with patch.dict(os.environ, {k: v for k, v in CREDENTIALS.items() if k != removed}, clear=True):
        with pytest.raises(ValueError, match=message):
            settings.Settings.from_env()


@pytest.mark.parametrize("delay", ["-1", "nan", "inf", "invalid"])
def test_thread_wait_must_be_finite_and_non_negative(monkeypatch, delay):
    monkeypatch.setattr(settings, "load_dotenv", Mock())
    with patch.dict(os.environ, {**CREDENTIALS, "MM_THREAD_WAIT_SECONDS": delay}, clear=True):
        with pytest.raises(ValueError):
            settings.Settings.from_env()


def test_defaults_and_url_settings(monkeypatch):
    monkeypatch.setattr(settings, "load_dotenv", Mock())
    with patch.dict(os.environ, CREDENTIALS, clear=True):
        config = settings.Settings.from_env()
        assert config.thread_wait_seconds == 5
        assert config.mattermost_url == "http://localhost:8065"
        assert config.bot_token_file.name == "mattermost-bot-token"
        assert "test-admin" not in repr(config)
    with patch.dict(os.environ, {**CREDENTIALS, "MM_THREAD_WAIT_SECONDS": "0", "MM_SCHEME": "https",
                                  "MM_PORT": "443", "MM_HOST": "mm.test"}, clear=True):
        config = settings.Settings.from_env()
        assert config.thread_wait_seconds == 0
        assert config.mattermost_connection == {
            "url": "mm.test", "scheme": "https", "port": 443, "request_timeout": 5,
        }


@pytest.mark.parametrize("env", [{}, {"LANGFUSE_TRACING_ENABLED": "false"}, {"LANGFUSE_PUBLIC_KEY": "public"}])
def test_disabled_and_incomplete_observability_never_open_client(monkeypatch, env):
    factory = Mock()
    monkeypatch.setattr(observability, "Langfuse", factory)
    with patch.dict(os.environ, env, clear=True):
        tracing = observability.Observability()
    with tracing.span("test") as active:
        assert active is None
    with tracing.workflow("thread", "request") as config:
        assert config == {}
    factory.assert_not_called()


def test_observability_propagates_session_and_marks_errors_without_payload(monkeypatch):
    observation = Mock()
    client = Mock()
    client.start_as_current_observation.return_value = nullcontext(observation)
    factory = Mock(return_value=client)
    handler = Mock()
    propagate = Mock(return_value=nullcontext())
    monkeypatch.setattr(observability, "Langfuse", factory)
    monkeypatch.setattr(observability, "CallbackHandler", handler)
    monkeypatch.setattr(observability, "propagate_attributes", propagate)
    with patch.dict(os.environ, {
        "LANGFUSE_PUBLIC_KEY": "public", "LANGFUSE_SECRET_KEY": "private", "LANGFUSE_HOST": "http://langfuse.test",
    }, clear=True):
        tracing = observability.Observability()
    assert factory.call_args.kwargs["base_url"] == "http://langfuse.test"
    with tracing.workflow("thread-123", "timeout") as config:
        assert config["callbacks"] == [handler.return_value]
    propagate.assert_called_once_with(session_id="thread-123", tags=["slurm-diploma", "mattermost"])
    client.start_as_current_observation.assert_called_once_with(name="support-workflow.timeout", as_type="chain")
    with pytest.raises(RuntimeError, match="sensitive"):
        with tracing.span("tool"):
            raise RuntimeError("sensitive")
    observation.update.assert_called_once_with(level="ERROR")
    assert observability.mask_payload(data="sensitive") == "<redacted>"
    assert observability.mask_payload(data=None) is None
    status = "langfuse.observation.status_message"
    result = observability.mask_errors(SimpleNamespace(spans={
        "a": SimpleNamespace(attributes={status: "sensitive"}), "b": SimpleNamespace(attributes={}),
    }))
    assert set(result.span_patches) == {"a"}
    assert tuple(result.span_patches["a"].delete_attributes) == (status,)


@pytest.mark.parametrize("external", [False, True])
def test_postgres_storage_initializes_schema_and_migrates(monkeypatch, tmp_path, external):
    mock_pool = Mock()
    conn = Mock()
    mock_pool.connection.return_value = nullcontext(conn)
    pool_factory = Mock(return_value=mock_pool)
    saver = Mock()
    migrate = Mock()
    register = Mock()
    monkeypatch.setattr(storage, "ConnectionPool", pool_factory)
    monkeypatch.setattr(storage, "PostgresSaver", saver)
    monkeypatch.setattr(storage, "migrate_sqlite", migrate)
    monkeypatch.setattr(storage.atexit, "register", register)
    path = tmp_path / "legacy.sqlite"
    variables = {"WORKFLOW_LEGACY_SQLITE": str(path), "POSTGRES_PASSWORD": "test-password"}
    if external:
        variables["WORKFLOW_DATABASE_URL"] = "postgresql://test@postgres.test/workflow"
    with patch.dict(os.environ, variables, clear=True):
        assert storage.open_workflow_storage() == (mock_pool, saver.return_value)
    assert ("password" in pool_factory.call_args.kwargs["kwargs"]) != external
    assert pool_factory.call_args.kwargs["conninfo"] == variables.get("WORKFLOW_DATABASE_URL", "")
    mock_pool.open.assert_called_once_with(wait=True)
    migrate.assert_called_once_with(conn, path)
    assert saver.call_args_list == [call(conn), call(mock_pool)]
    assert conn.execute.call_args_list[0] == call("SELECT pg_advisory_lock(42705)")
    assert conn.execute.call_args_list[-1] == call("SELECT pg_advisory_unlock(42705)")
    register.assert_called_once_with(mock_pool.close)


def test_failed_postgres_migration_always_releases_lock_and_pool(monkeypatch):
    conn = Mock()
    pool = Mock()
    pool.connection.return_value = nullcontext(conn)
    monkeypatch.setattr(storage, "ConnectionPool", Mock(return_value=pool))
    monkeypatch.setattr(storage, "PostgresSaver", Mock())
    monkeypatch.setattr(storage, "migrate_sqlite", Mock(side_effect=RuntimeError("migration failed")))
    with pytest.raises(RuntimeError, match="migration failed"):
        storage.open_workflow_storage()
    assert conn.execute.call_args == call("SELECT pg_advisory_unlock(42705)")
    pool.close.assert_called_once()


def test_sqlite_migration_copies_interrupted_state_and_metadata_once(monkeypatch, tmp_path):
    path = tmp_path / "legacy.sqlite"
    builder = StateGraph(dict)

    def needs_approval(state):
        return {"decision": interrupt("approve")}

    builder.add_node("approve", needs_approval)
    builder.add_edge(START, "approve")
    builder.add_edge("approve", END)
    config = {"configurable": {"thread_id": "thread"}}
    with SqliteSaver.from_conn_string(str(path)) as old:
        builder.compile(checkpointer=old).invoke({"message": "old"}, config)
    with closing(sqlite3.connect(path)) as old:
        old.executescript("""
            CREATE TABLE workflow_requests(thread_id, request_id, active);
            INSERT INTO workflow_requests VALUES ('thread', 'post', 1);
            CREATE TABLE workflow_posts(request_id, purpose, post_id);
            INSERT INTO workflow_posts VALUES ('post', 'user', 'card');
        """)

    copied_rows = []
    cursor = Mock()
    cursor.executemany.side_effect = lambda statement, rows: copied_rows.append(list(rows))
    conn = Mock()
    conn.transaction.return_value = nullcontext()
    conn.cursor.return_value = nullcontext(cursor)
    conn.execute.return_value.fetchone.return_value = None
    postgres = Mock()
    monkeypatch.setattr(migrate_sqlite, "PostgresSaver", Mock(return_value=postgres))
    migrate_sqlite.migrate_sqlite(conn, path)
    assert postgres.put.called
    assert any(channel == "__interrupt__" for entry in postgres.put_writes.call_args_list
               for channel, _ in entry.args[1])
    assert copied_rows == [[("thread", "post", True)], [("post", "user", "card")]]
    assert conn.execute.call_args == call("INSERT INTO workflow_migrations VALUES (%s)", (migrate_sqlite.MIGRATION,))
    postgres.reset_mock()
    conn.execute.return_value.fetchone.return_value = (1,)
    migrate_sqlite.migrate_sqlite(conn, path)
    migrate_sqlite.migrate_sqlite(conn, tmp_path / "missing.sqlite")
    postgres.put.assert_not_called()


def test_sqlite_migration_supports_legacy_writes_without_task_paths(monkeypatch, tmp_path):
    path = tmp_path / "legacy.sqlite"
    config = {"configurable": {"thread_id": "thread", "checkpoint_ns": "", "checkpoint_id": "checkpoint"}}
    with SqliteSaver.from_conn_string(str(path)) as old:
        old.put(config, {
            "id": "checkpoint", "v": 4, "channel_values": {"state": "pending"}, "channel_versions": {"state": 1},
        }, {}, {})
        old.put_writes(config, [("__interrupt__", "approve")], "task")
    with closing(sqlite3.connect(path)) as old:
        old.execute("ALTER TABLE writes DROP COLUMN task_path")

    conn = Mock()
    conn.transaction.return_value = nullcontext()
    conn.cursor.return_value = nullcontext(Mock())
    conn.execute.return_value.fetchone.return_value = None
    postgres = Mock()
    monkeypatch.setattr(migrate_sqlite, "PostgresSaver", Mock(return_value=postgres))
    migrate_sqlite.migrate_sqlite(conn, path)
    postgres.put_writes.assert_called_once_with(config, [("__interrupt__", "approve")], "task", task_path="")


@pytest.mark.parametrize("startup_error", [None, RuntimeError("broken config")])
def test_application_entry_point(settings, monkeypatch, startup_error):
    from app.mattermost import bot
    from deploy.mattermost import init
    launch = Mock(side_effect=startup_error)
    monkeypatch.setattr(bot, "run_bot", launch)
    monkeypatch.setattr(init, "initialize_mattermost", Mock(return_value="token"))
    monkeypatch.setattr("app.core.settings.Settings.from_env", Mock(return_value=settings))
    setup_signal = Mock()
    monkeypatch.setattr("signal.signal", setup_signal)
    if startup_error:
        with pytest.raises(SystemExit, match="Application startup failed: broken config"):
            runpy.run_module("app.__main__", run_name="__main__")
    else:
        runpy.run_module("app.__main__", run_name="__main__")
    launch.assert_called_once_with(settings, "token")
    with pytest.raises(SystemExit) as stopped:
        setup_signal.call_args.args[1](None, None)
    assert stopped.value.code == 0
