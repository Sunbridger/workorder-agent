"""One-off migration from the old SQLite demo database to MySQL.

Usage:
    cd backend
    .venv/bin/python scripts/migrate_sqlite_to_mysql.py
"""

import sqlite3
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

from app import db  # noqa: E402


SQLITE_PATH = BACKEND_DIR / "data" / "workorder.db"

TABLES = [
    "users",
    "tickets",
    "ticket_events",
    "agent_sessions",
    "pending_actions",
    "agent_runs",
    "conversation_messages",
    "run_checkpoints",
]


def mysql_columns(connection, table: str) -> list[str]:
    rows = connection.execute(
        """
        SELECT column_name AS name
        FROM information_schema.columns
        WHERE table_schema = DATABASE() AND table_name = ?
        ORDER BY ordinal_position
        """,
        (table,),
    ).fetchall()
    return [row["name"] for row in rows]


def main() -> None:
    if not SQLITE_PATH.exists():
        print("没有找到 {}，跳过迁移".format(SQLITE_PATH))
        return

    db.init_db()
    sqlite = sqlite3.connect(str(SQLITE_PATH))
    sqlite.row_factory = sqlite3.Row

    with db.get_db() as mysql:
        for table in TABLES:
            try:
                rows = sqlite.execute("SELECT * FROM {}".format(table)).fetchall()
            except sqlite3.OperationalError:
                print("{}: SQLite 不存在，跳过".format(table))
                continue
            if not rows:
                print("{}: 0".format(table))
                continue

            target_columns = set(mysql_columns(mysql, table))
            source_columns = [
                column
                for column in rows[0].keys()
                if column in target_columns
            ]
            if not source_columns:
                print("{}: 没有可迁移列".format(table))
                continue

            quoted = ", ".join("`{}`".format(column) for column in source_columns)
            placeholders = ", ".join(
                ":" + column for column in source_columns
            )
            sql = "REPLACE INTO {} ({}) VALUES ({})".format(
                table, quoted, placeholders
            )
            payload = [
                {column: row[column] for column in source_columns}
                for row in rows
            ]
            mysql.executemany(sql, payload)
            print("{}: {}".format(table, len(payload)))

    sqlite.close()
    print("迁移完成")


if __name__ == "__main__":
    main()
