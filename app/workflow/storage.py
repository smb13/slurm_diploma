import atexit
import os
from pathlib import Path

from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import tuple_row
from psycopg_pool import ConnectionPool

from app.workflow.migrate_sqlite import migrate_sqlite


def open_workflow_storage():
    conninfo = os.getenv("WORKFLOW_DATABASE_URL", "").strip()
    options = {} if conninfo else {
        "host": os.getenv("WORKFLOW_DB_HOST", "localhost"),
        "dbname": "workflow",
        "user": "mattermost",
        "password": os.getenv("POSTGRES_PASSWORD", ""),
    }
    pool = ConnectionPool(
        conninfo=conninfo,
        kwargs={**options, "autocommit": True, "prepare_threshold": 0, "row_factory": tuple_row},
        min_size=1, max_size=3, open=False,
    )
    try:
        pool.open(wait=True)
        with pool.connection() as conn:
            conn.execute("SELECT pg_advisory_lock(42705)")
            try:
                PostgresSaver(conn).setup()
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS workflow_requests (
                        thread_id TEXT NOT NULL, request_id TEXT PRIMARY KEY, active BOOLEAN NOT NULL
                    );
                    CREATE UNIQUE INDEX IF NOT EXISTS active_workflow_thread
                        ON workflow_requests(thread_id) WHERE active;
                    CREATE TABLE IF NOT EXISTS workflow_posts (
                        request_id TEXT NOT NULL, purpose TEXT NOT NULL, post_id TEXT NOT NULL,
                        PRIMARY KEY(request_id, purpose)
                    );
                    CREATE TABLE IF NOT EXISTS workflow_migrations (name TEXT PRIMARY KEY);
                """, prepare=False)
                legacy_path = Path(
                    os.getenv("WORKFLOW_LEGACY_SQLITE")
                    or os.getenv("WORKFLOW_DB", ".secrets/support-workflow.sqlite3")
                )
                migrate_sqlite(conn, legacy_path)
            finally:
                conn.execute("SELECT pg_advisory_unlock(42705)")
    except Exception:
        pool.close()
        raise
    atexit.register(pool.close)
    return pool, PostgresSaver(pool)
