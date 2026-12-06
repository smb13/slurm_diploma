import logging
import sqlite3
from contextlib import closing
from itertools import groupby

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.sqlite import SqliteSaver

logger = logging.getLogger(__name__)
MIGRATION = "support-workflow-sqlite"


def copy_checkpoints(source, target):
    legacy = SqliteSaver(source)
    has_task_path = any(column[1] == "task_path" for column in source.execute("PRAGMA table_info(writes)"))
    for entry in legacy.list(None):
        config = entry.parent_config or {"configurable": {
            "thread_id": entry.config["configurable"]["thread_id"],
            "checkpoint_ns": entry.config["configurable"]["checkpoint_ns"],
        }}
        target.put(config, entry.checkpoint, entry.metadata, entry.checkpoint["channel_versions"])
        if not entry.pending_writes:
            continue
        paths = {}
        if has_task_path:
            keys = entry.config["configurable"]
            paths = dict(source.execute(
                """SELECT DISTINCT task_id, task_path FROM writes
                   WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?""",
                (keys["thread_id"], keys["checkpoint_ns"], keys["checkpoint_id"]),
            ))
        for task_id, writes in groupby(entry.pending_writes, key=lambda write: write[0]):
            target.put_writes(
                entry.config, [(channel, value) for _, channel, value in writes],
                task_id, task_path=paths.get(task_id, ""),
            )


def migrate_sqlite(conn, path):
    if not path.is_file() or conn.execute(
        "SELECT 1 FROM workflow_migrations WHERE name = %s", (MIGRATION,),
    ).fetchone():
        return

    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as source, conn.transaction():
        tables = {name for (name,) in source.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "checkpoints" in tables:
            copy_checkpoints(source, PostgresSaver(conn))
        with conn.cursor() as cursor:
            if "workflow_requests" in tables:
                cursor.executemany(
                    "INSERT INTO workflow_requests VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                    ((thread_id, request_id, bool(active)) for thread_id, request_id, active in source.execute(
                        "SELECT thread_id, request_id, active FROM workflow_requests",
                    )),
                )
            if "workflow_posts" in tables:
                cursor.executemany(
                    "INSERT INTO workflow_posts VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                    source.execute("SELECT request_id, purpose, post_id FROM workflow_posts"),
                )
        conn.execute("INSERT INTO workflow_migrations VALUES (%s)", (MIGRATION,))
    logger.info("Existing workflow checkpoints and Mattermost approvals migrated to PostgreSQL")
