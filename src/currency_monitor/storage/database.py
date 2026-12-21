"""Менеджер подключений к базе данных SQLite."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class Database:
    """Обёртка над SQLite с поддержкой внешних ключей и контекстных транзакций."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)

    def ensure_parent_dir(self) -> None:
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """Открыть соединение SQLite с включённым контролем внешних ключей."""
        self.ensure_parent_dir()
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
