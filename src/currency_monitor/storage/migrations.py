"""Система версионированных SQL-миграций для SQLite."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from currency_monitor.storage.database import Database

logger = logging.getLogger(__name__)

_MIGRATION_PATTERN = re.compile(r"^(\d+)_.*\.sql$")


@dataclass(frozen=True)
class AppliedMigration:
    version: int
    filename: str
    applied_at: str


class MigrationRunner:
    """Применение и отслеживание SQL-миграций в таблице schema_migrations."""

    def __init__(self, db: Database, migrations_dir: Path | str) -> None:
        self.db = db
        self.migrations_dir = Path(migrations_dir)

    def _ensure_migrations_table(self) -> None:
        with self.db.connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    filename TEXT NOT NULL UNIQUE,
                    applied_at TEXT NOT NULL DEFAULT (datetime('now'))
                );
                """
            )

    def discover_migrations(self) -> list[tuple[int, Path]]:
        """Найти все файлы миграций вида NNN_description.sql, отсортированные по версии."""
        if not self.migrations_dir.exists():
            raise FileNotFoundError(f"Каталог миграций не найден: {self.migrations_dir}")

        discovered: list[tuple[int, Path]] = []
        for path in sorted(self.migrations_dir.iterdir()):
            if not path.is_file():
                continue
            match = _MIGRATION_PATTERN.match(path.name)
            if match:
                discovered.append((int(match.group(1)), path))

        discovered.sort(key=lambda item: item[0])
        return discovered

    def get_applied_migrations(self) -> list[AppliedMigration]:
        """Вернуть список уже применённых миграций."""
        self._ensure_migrations_table()
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT version, filename, applied_at FROM schema_migrations ORDER BY version ASC"
            ).fetchall()
        return [
            AppliedMigration(
                version=int(row["version"]),
                filename=str(row["filename"]),
                applied_at=str(row["applied_at"]),
            )
            for row in rows
        ]

    def apply_pending(self) -> list[str]:
        """Применить все неприменённые миграции по порядку и вернуть их имена."""
        self._ensure_migrations_table()
        applied_versions = {m.version for m in self.get_applied_migrations()}
        newly_applied: list[str] = []

        for version, sql_path in self.discover_migrations():
            if version in applied_versions:
                continue

            sql_content = sql_path.read_text(encoding="utf-8")
            logger.info("Применение миграции %s (версия %d)...", sql_path.name, version)

            with self.db.connect() as conn:
                conn.executescript(sql_content)
                conn.execute(
                    "INSERT INTO schema_migrations (version, filename) VALUES (?, ?)",
                    (version, sql_path.name),
                )

            newly_applied.append(sql_path.name)
            logger.info("Миграция %s успешно применена.", sql_path.name)

        return newly_applied
