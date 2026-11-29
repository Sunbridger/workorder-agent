import json
import re
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import pymysql
from pymysql.cursors import DictCursor

from app.config import settings


SCHEMA_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS users (
        id VARCHAR(64) PRIMARY KEY,
        name VARCHAR(128) NOT NULL,
        `role` VARCHAR(32) NOT NULL,
        department VARCHAR(64) NOT NULL,
        active TINYINT(1) NOT NULL DEFAULT 1
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS tickets (
        id VARCHAR(64) PRIMARY KEY,
        title VARCHAR(255) NOT NULL,
        description MEDIUMTEXT NOT NULL,
        status VARCHAR(32) NOT NULL,
        priority VARCHAR(32) NOT NULL,
        creator_id VARCHAR(64) NOT NULL,
        assignee_id VARCHAR(64) NULL,
        `role` VARCHAR(32) NOT NULL,
        category VARCHAR(64) NULL,
        resolution MEDIUMTEXT NULL,
        created_at VARCHAR(40) NOT NULL,
        updated_at VARCHAR(40) NOT NULL,
        KEY idx_tickets_assignee_updated (assignee_id, updated_at),
        KEY idx_tickets_status_updated (status, updated_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS ticket_events (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        ticket_id VARCHAR(64) NOT NULL,
        event_type VARCHAR(64) NOT NULL,
        operator_id VARCHAR(64) NOT NULL,
        payload_json LONGTEXT NOT NULL,
        created_at VARCHAR(40) NOT NULL,
        KEY idx_ticket_events_ticket (ticket_id, created_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS agent_sessions (
        session_id VARCHAR(128) PRIMARY KEY,
        user_id VARCHAR(64) NOT NULL,
        last_run_id VARCHAR(64) NULL,
        context_json LONGTEXT NOT NULL,
        updated_at VARCHAR(40) NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS pending_actions (
        action_id VARCHAR(64) PRIMARY KEY,
        session_id VARCHAR(128) NOT NULL,
        run_id VARCHAR(64) NOT NULL,
        user_id VARCHAR(64) NOT NULL,
        tool_name VARCHAR(64) NOT NULL,
        arguments_json LONGTEXT NOT NULL,
        status VARCHAR(32) NOT NULL,
        created_at VARCHAR(40) NOT NULL,
        expires_at VARCHAR(40) NOT NULL,
        plan_version INT NOT NULL DEFAULT 1,
        step_id VARCHAR(64) NULL,
        args_hash VARCHAR(64) NULL,
        KEY idx_pending_actions_session (session_id, user_id, status)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS agent_runs (
        run_id VARCHAR(64) PRIMARY KEY,
        session_id VARCHAR(128) NOT NULL,
        user_id VARCHAR(64) NOT NULL,
        message MEDIUMTEXT NOT NULL,
        response_json LONGTEXT NOT NULL,
        created_at VARCHAR(40) NOT NULL,
        KEY idx_agent_runs_session (session_id, created_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS conversation_messages (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        session_id VARCHAR(128) NOT NULL,
        run_id VARCHAR(64) NOT NULL,
        user_id VARCHAR(64) NOT NULL,
        `role` VARCHAR(16) NOT NULL,
        content MEDIUMTEXT NOT NULL,
        created_at VARCHAR(40) NOT NULL,
        KEY idx_conversation_messages_session (session_id, id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS run_checkpoints (
        run_id VARCHAR(64) PRIMARY KEY,
        session_id VARCHAR(128) NOT NULL,
        user_id VARCHAR(64) NOT NULL,
        status VARCHAR(32) NOT NULL,
        state_json LONGTEXT NOT NULL,
        updated_at VARCHAR(40) NOT NULL,
        KEY idx_run_checkpoints_session (session_id, user_id, status, updated_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
]


_PLACEHOLDER_RE = re.compile(r"\?")
_NAMED_RE = re.compile(r"(?<!:):([A-Za-z_][A-Za-z0-9_]*)")


def _convert_sql(sql: str) -> str:
    """Translate qmark/named placeholders to PyMySQL placeholders."""
    text = sql.replace("INSERT OR REPLACE", "REPLACE")
    text = _PLACEHOLDER_RE.sub("%s", text)
    text = _NAMED_RE.sub(r"%(\1)s", text)
    return text


class MySQLConnection:
    def __init__(self, connection: pymysql.connections.Connection) -> None:
        self._connection = connection

    def execute(self, sql: str, params: Any = None) -> Any:
        cursor = self._connection.cursor()
        cursor.execute(_convert_sql(sql), params)
        return cursor

    def executemany(self, sql: str, params: List[Any]) -> Any:
        cursor = self._connection.cursor()
        cursor.executemany(_convert_sql(sql), params)
        return cursor

    def executescript(self, script: str) -> None:
        for statement in script.split(";"):
            if statement.strip():
                self.execute(statement)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)


@contextmanager
def get_db() -> Any:
    connection = pymysql.connect(
        host=settings.mysql_host,
        port=settings.mysql_port,
        user=settings.mysql_user,
        password=settings.mysql_password,
        database=settings.mysql_database,
        charset="utf8mb4",
        cursorclass=DictCursor,
        autocommit=False,
    )
    wrapped = MySQLConnection(connection)
    try:
        yield wrapped
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ensure_database() -> None:
    connection = pymysql.connect(
        host=settings.mysql_host,
        port=settings.mysql_port,
        user=settings.mysql_user,
        password=settings.mysql_password,
        charset="utf8mb4",
        autocommit=True,
    )
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "CREATE DATABASE IF NOT EXISTS `{}` "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci".format(
                    settings.mysql_database
                )
            )
    finally:
        connection.close()


def _ensure_column(
    connection: MySQLConnection,
    table: str,
    column: str,
    ddl: str,
) -> None:
    row = connection.execute(
        """
        SELECT COUNT(*) AS count
        FROM information_schema.columns
        WHERE table_schema = DATABASE() AND table_name = ? AND column_name = ?
        """,
        (table, column),
    ).fetchone()
    if not row or int(row["count"]) == 0:
        connection.execute("ALTER TABLE {} ADD COLUMN {}".format(table, ddl))


def _ensure_index(
    connection: MySQLConnection,
    table: str,
    index_name: str,
    columns: str,
) -> None:
    row = connection.execute(
        """
        SELECT COUNT(*) AS count
        FROM information_schema.statistics
        WHERE table_schema = DATABASE() AND table_name = ? AND index_name = ?
        """,
        (table, index_name),
    ).fetchone()
    if not row or int(row["count"]) == 0:
        connection.execute(
            "CREATE INDEX {} ON {} {}".format(index_name, table, columns)
        )


def _load_seed(name: str) -> List[Dict[str, Any]]:
    from app.config import BACKEND_DIR

    path = BACKEND_DIR / "data" / name
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def init_db() -> None:
    _ensure_database()
    with get_db() as connection:
        for statement in SCHEMA_STATEMENTS:
            connection.execute(statement)

        _ensure_column(
            connection,
            "pending_actions",
            "plan_version",
            "plan_version INT NOT NULL DEFAULT 1",
        )
        _ensure_column(
            connection,
            "pending_actions",
            "step_id",
            "step_id VARCHAR(64) NULL",
        )
        _ensure_column(
            connection,
            "pending_actions",
            "args_hash",
            "args_hash VARCHAR(64) NULL",
        )
        _ensure_index(
            connection,
            "conversation_messages",
            "idx_conversation_messages_session",
            "(session_id, id)",
        )
        _ensure_index(
            connection,
            "run_checkpoints",
            "idx_run_checkpoints_session",
            "(session_id, user_id, status, updated_at)",
        )

        user_count = connection.execute(
            "SELECT COUNT(*) AS count FROM users"
        ).fetchone()["count"]
        if int(user_count) == 0:
            users = _load_seed("seed_users.json")
            connection.executemany(
                """
                INSERT INTO users (id, name, `role`, department, active)
                VALUES (:id, :name, :role, :department, :active)
                """,
                users,
            )

        ticket_count = connection.execute(
            "SELECT COUNT(*) AS count FROM tickets"
        ).fetchone()["count"]
        if int(ticket_count) == 0:
            tickets = _load_seed("seed_tickets.json")
            connection.executemany(
                """
                INSERT INTO tickets (
                    id, title, description, status, priority, creator_id,
                    assignee_id, `role`, category, resolution, created_at, updated_at
                )
                VALUES (
                    :id, :title, :description, :status, :priority, :creator_id,
                    :assignee_id, :role, :category, :resolution, :created_at, :updated_at
                )
                """,
                tickets,
            )


def row_to_dict(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    return dict(row) if row else None


def get_user(user_id: str) -> Optional[Dict[str, Any]]:
    with get_db() as connection:
        row = connection.execute(
            "SELECT * FROM users WHERE id = ? AND active = 1", (user_id,)
        ).fetchone()
    user = row_to_dict(row)
    if user:
        user["active"] = bool(user["active"])
    return user


def list_users() -> List[Dict[str, Any]]:
    with get_db() as connection:
        rows = connection.execute(
            "SELECT * FROM users WHERE active = 1 ORDER BY `role`, name"
        ).fetchall()
    users = [dict(row) for row in rows]
    for user in users:
        user["active"] = bool(user["active"])
    return users


def find_user_by_name(name: str) -> Optional[Dict[str, Any]]:
    with get_db() as connection:
        row = connection.execute(
            "SELECT * FROM users WHERE active = 1 AND (name = ? OR id = ?) LIMIT 1",
            (name, name),
        ).fetchone()
    user = row_to_dict(row)
    if user:
        user["active"] = bool(user["active"])
    return user


def search_users(
    keyword: str,
    role: Optional[str] = None,
    limit: int = 3,
) -> List[Dict[str, Any]]:
    pattern = "%{}%".format(keyword)
    clauses = ["active = 1", "(name LIKE ? OR department LIKE ? OR id = ?)"]
    params: List[Any] = [pattern, pattern, keyword]
    if role:
        clauses.append("`role` = ?")
        params.append(role)
    params.append(max(1, min(limit, 20)))
    with get_db() as connection:
        rows = connection.execute(
            "SELECT * FROM users WHERE {} ORDER BY name LIMIT ?".format(
                " AND ".join(clauses)
            ),
            params,
        ).fetchall()
    users = [dict(row) for row in rows]
    for user in users:
        user["active"] = bool(user["active"])
    return users


def get_ticket(ticket_id: str) -> Optional[Dict[str, Any]]:
    with get_db() as connection:
        row = connection.execute(
            "SELECT * FROM tickets WHERE id = ?", (ticket_id,)
        ).fetchone()
    return row_to_dict(row)


def query_tickets(
    assignee_id: Optional[str] = None,
    status: Optional[str] = None,
    keyword: Optional[str] = None,
    time_range_days: Optional[int] = None,
    limit: int = 10,
) -> List[Dict[str, Any]]:
    clauses = []
    params: List[Any] = []

    if assignee_id:
        clauses.append("assignee_id = ?")
        params.append(assignee_id)
    if status:
        if status == "open":
            clauses.append("status IN ('open', 'pending_assignment', 'in_progress')")
        else:
            clauses.append("status = ?")
            params.append(status)
    if keyword:
        clauses.append("(title LIKE ? OR description LIKE ? OR category LIKE ?)")
        like_keyword = "%{}%".format(keyword)
        params.extend([like_keyword, like_keyword, like_keyword])
    if time_range_days:
        start = datetime.now(timezone.utc) - timedelta(days=time_range_days)
        clauses.append("updated_at >= ?")
        params.append(start.isoformat(timespec="seconds"))

    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    params.append(max(1, min(limit, 50)))
    with get_db() as connection:
        rows = connection.execute(
            "SELECT * FROM tickets{} ORDER BY updated_at DESC LIMIT ?".format(where),
            params,
        ).fetchall()
    return [dict(row) for row in rows]


def list_history_tickets() -> List[Dict[str, Any]]:
    with get_db() as connection:
        rows = connection.execute(
            """
            SELECT * FROM tickets
            WHERE resolution IS NOT NULL AND TRIM(resolution) != ''
            ORDER BY updated_at DESC
            """
        ).fetchall()
    return [dict(row) for row in rows]


def summarize_tickets(
    assignee_id: Optional[str],
    start_date: Optional[str],
    end_date: Optional[str],
) -> List[Dict[str, Any]]:
    clauses = ["status = 'closed'"]
    params: List[Any] = []
    if assignee_id:
        clauses.append("assignee_id = ?")
        params.append(assignee_id)
    if start_date:
        clauses.append("updated_at >= ?")
        params.append(start_date)
    if end_date:
        clauses.append("updated_at <= ?")
        params.append(end_date)
    with get_db() as connection:
        rows = connection.execute(
            "SELECT * FROM tickets WHERE {} ORDER BY updated_at DESC".format(
                " AND ".join(clauses)
            ),
            params,
        ).fetchall()
    return [dict(row) for row in rows]


def next_ticket_id() -> str:
    with get_db() as connection:
        rows = connection.execute("SELECT id FROM tickets").fetchall()
    highest = 1000
    for row in rows:
        value = str(row["id"])
        if value.startswith("WO-"):
            try:
                highest = max(highest, int(value[3:]))
            except ValueError:
                continue
    return "WO-{}".format(highest + 1)


def insert_ticket(values: Dict[str, Any]) -> Dict[str, Any]:
    with get_db() as connection:
        connection.execute(
            """
            INSERT INTO tickets (
                id, title, description, status, priority, creator_id,
                assignee_id, `role`, category, resolution, created_at, updated_at
            )
            VALUES (
                :id, :title, :description, :status, :priority, :creator_id,
                :assignee_id, :role, :category, :resolution, :created_at, :updated_at
            )
            """,
            values,
        )
    return get_ticket(values["id"]) or values


def update_ticket_fields(ticket_id: str, fields: Dict[str, Any]) -> Dict[str, Any]:
    allowed = {"status", "assignee_id", "resolution", "updated_at"}
    updates = {key: value for key, value in fields.items() if key in allowed}
    if updates:
        assign_sql = ", ".join("{} = ?".format(key) for key in updates)
        params = list(updates.values()) + [ticket_id]
        with get_db() as connection:
            connection.execute(
                "UPDATE tickets SET {} WHERE id = ?".format(assign_sql), params
            )
    return get_ticket(ticket_id) or {}


def add_ticket_event(
    ticket_id: str,
    event_type: str,
    operator_id: str,
    payload: Dict[str, Any],
) -> None:
    with get_db() as connection:
        connection.execute(
            """
            INSERT INTO ticket_events (
                ticket_id, event_type, operator_id, payload_json, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                ticket_id,
                event_type,
                operator_id,
                json.dumps(payload, ensure_ascii=False),
                utc_now(),
            ),
        )


def list_ticket_events(ticket_id: str) -> List[Dict[str, Any]]:
    with get_db() as connection:
        rows = connection.execute(
            "SELECT * FROM ticket_events WHERE ticket_id = ? ORDER BY created_at ASC",
            (ticket_id,),
        ).fetchall()
    events: List[Dict[str, Any]] = []
    for row in rows:
        event = dict(row)
        raw_payload = event.pop("payload_json", None)
        try:
            event["payload"] = json.loads(raw_payload or "{}")
        except json.JSONDecodeError:
            event["payload"] = {}
        events.append(event)
    return events


def get_session(session_id: str) -> Optional[Dict[str, Any]]:
    with get_db() as connection:
        row = connection.execute(
            "SELECT * FROM agent_sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
    session = row_to_dict(row)
    if session:
        session["context"] = json.loads(session.pop("context_json") or "{}")
    return session


def upsert_session(
    session_id: str,
    user_id: str,
    last_run_id: str,
    context: Dict[str, Any],
) -> None:
    with get_db() as connection:
        connection.execute(
            """
            INSERT INTO agent_sessions (
                session_id, user_id, last_run_id, context_json, updated_at
            ) VALUES (?, ?, ?, ?, ?)
            ON DUPLICATE KEY UPDATE
                user_id = VALUES(user_id),
                last_run_id = VALUES(last_run_id),
                context_json = VALUES(context_json),
                updated_at = VALUES(updated_at)
            """,
            (
                session_id,
                user_id,
                last_run_id,
                json.dumps(context, ensure_ascii=False),
                utc_now(),
            ),
        )


def save_run(
    run_id: str,
    session_id: str,
    user_id: str,
    message: str,
    response: Dict[str, Any],
) -> None:
    with get_db() as connection:
        connection.execute(
            """
            REPLACE INTO agent_runs (
                run_id, session_id, user_id, message, response_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                session_id,
                user_id,
                message,
                json.dumps(response, ensure_ascii=False),
                utc_now(),
            ),
        )


def get_run(run_id: str) -> Optional[Dict[str, Any]]:
    with get_db() as connection:
        row = connection.execute(
            "SELECT * FROM agent_runs WHERE run_id = ?", (run_id,)
        ).fetchone()
    result = row_to_dict(row)
    if result:
        result["response"] = json.loads(result.pop("response_json"))
    return result


def save_run_checkpoint(state: Dict[str, Any]) -> None:
    with get_db() as connection:
        connection.execute(
            """
            INSERT INTO run_checkpoints (
                run_id, session_id, user_id, status, state_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON DUPLICATE KEY UPDATE
                session_id = VALUES(session_id),
                user_id = VALUES(user_id),
                status = VALUES(status),
                state_json = VALUES(state_json),
                updated_at = VALUES(updated_at)
            """,
            (
                state["run_id"],
                state["session_id"],
                state["user_id"],
                state["status"],
                json.dumps(state, ensure_ascii=False),
                utc_now(),
            ),
        )


def get_run_checkpoint(run_id: str) -> Optional[Dict[str, Any]]:
    with get_db() as connection:
        row = connection.execute(
            "SELECT * FROM run_checkpoints WHERE run_id = ?", (run_id,)
        ).fetchone()
    result = row_to_dict(row)
    if result:
        result["state"] = json.loads(result.pop("state_json"))
    return result


def find_latest_paused_run(
    session_id: str, user_id: str
) -> Optional[Dict[str, Any]]:
    with get_db() as connection:
        row = connection.execute(
            """
            SELECT * FROM run_checkpoints
            WHERE session_id = ? AND user_id = ? AND status = 'paused'
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (session_id, user_id),
        ).fetchone()
    result = row_to_dict(row)
    if result:
        result["state"] = json.loads(result.pop("state_json"))
    return result


def append_conversation_turn(
    session_id: str,
    run_id: str,
    user_id: str,
    user_message: str,
    assistant_message: str,
) -> None:
    created_at = utc_now()
    with get_db() as connection:
        connection.execute(
            """
            INSERT INTO conversation_messages (
                session_id, run_id, user_id, `role`, content, created_at
            ) VALUES (?, ?, ?, 'user', ?, ?)
            """,
            (session_id, run_id, user_id, user_message, created_at),
        )
        connection.execute(
            """
            INSERT INTO conversation_messages (
                session_id, run_id, user_id, `role`, content, created_at
            ) VALUES (?, ?, ?, 'assistant', ?, ?)
            """,
            (session_id, run_id, user_id, assistant_message, created_at),
        )


def list_conversation_messages(
    session_id: str,
    after_id: int = 0,
) -> List[Dict[str, Any]]:
    with get_db() as connection:
        rows = connection.execute(
            """
            SELECT id, session_id, run_id, user_id, `role`, content, created_at
            FROM conversation_messages
            WHERE session_id = ? AND id > ?
            ORDER BY id ASC
            """,
            (session_id, after_id),
        ).fetchall()
    return [dict(row) for row in rows]


def create_pending_action(
    action_id: str,
    session_id: str,
    run_id: str,
    user_id: str,
    tool_name: str,
    arguments: Dict[str, Any],
    plan_version: int = 1,
    step_id: Optional[str] = None,
    args_hash: Optional[str] = None,
) -> Dict[str, Any]:
    created_at = datetime.now(timezone.utc)
    expires_at = created_at + timedelta(minutes=30)
    with get_db() as connection:
        connection.execute(
            """
            INSERT INTO pending_actions (
                action_id, session_id, run_id, user_id, tool_name,
                arguments_json, status, created_at, expires_at,
                plan_version, step_id, args_hash
            ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?)
            """,
            (
                action_id,
                session_id,
                run_id,
                user_id,
                tool_name,
                json.dumps(arguments, ensure_ascii=False),
                created_at.isoformat(timespec="seconds"),
                expires_at.isoformat(timespec="seconds"),
                plan_version,
                step_id,
                args_hash,
            ),
        )
    return get_pending_action(action_id) or {}


def get_pending_action(action_id: str) -> Optional[Dict[str, Any]]:
    with get_db() as connection:
        row = connection.execute(
            "SELECT * FROM pending_actions WHERE action_id = ?", (action_id,)
        ).fetchone()
    action = row_to_dict(row)
    if action:
        action["arguments"] = json.loads(action.pop("arguments_json") or "{}")
        action["expired"] = action["expires_at"] < utc_now()
    return action


def finish_pending_action(action_id: str, status: str) -> None:
    with get_db() as connection:
        connection.execute(
            "UPDATE pending_actions SET status = ? WHERE action_id = ?",
            (status, action_id),
        )
