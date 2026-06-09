"""SQLite-backed conversation memory, scoped per agent and per chat."""

from __future__ import annotations

import sqlite3

import config


class MemoryManager:
    def __init__(self) -> None:
        config.DB_DIR.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(config.MEMORY_DB_PATH, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    def _init_db(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent TEXT NOT NULL,
                chat_id TEXT NOT NULL DEFAULT 'default',
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                timestamp TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        # Forward-compatible upgrade for older single-column databases.
        try:
            self._conn.execute("ALTER TABLE conversations ADD COLUMN chat_id TEXT NOT NULL DEFAULT 'default'")
        except sqlite3.OperationalError:
            pass
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_conv_agent_chat ON conversations(agent, chat_id, id)"
        )
        self._conn.commit()

    def add_message(self, agent: str, role: str, content: str, chat_id: str = "default") -> None:
        self._conn.execute(
            "INSERT INTO conversations (agent, chat_id, role, content) VALUES (?, ?, ?, ?)",
            (agent, chat_id, role, content),
        )
        self._conn.commit()

    def get_history(self, agent: str, chat_id: str = "default", limit: int = 20) -> list[dict]:
        cursor = self._conn.execute(
            """
            SELECT role, content FROM conversations
            WHERE agent = ? AND chat_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (agent, chat_id, limit),
        )
        rows = cursor.fetchall()
        return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]

    def clear_history(self, agent: str | None = None, chat_id: str = "default") -> None:
        if agent is None:
            self._conn.execute("DELETE FROM conversations WHERE chat_id = ?", (chat_id,))
        else:
            self._conn.execute(
                "DELETE FROM conversations WHERE agent = ? AND chat_id = ?", (agent, chat_id)
            )
        self._conn.commit()

    def recent_activity(self, limit: int = 15) -> list[dict]:
        cursor = self._conn.execute(
            """
            SELECT agent, role, content, timestamp FROM conversations
            ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        )
        return [dict(r) for r in cursor.fetchall()]
