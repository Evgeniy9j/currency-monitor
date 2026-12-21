"""Файловый TTL-кэш для HTTP-ответов внешних источников."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path

logger = logging.getLogger(__name__)


class FileCache:
    """Простой и потокобезопасный файловый кэш с контролем времени жизни (TTL)."""

    def __init__(self, directory: Path | str, ttl_seconds: int = 3600, enabled: bool = True) -> None:
        self.directory = Path(directory)
        self.ttl_seconds = max(0, int(ttl_seconds))
        self.enabled = enabled

    def _key_to_path(self, key: str) -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return self.directory / f"{digest}.json"

    def get(self, key: str) -> str | None:
        """Получить значение из кэша, если запись существует и не истекла по TTL."""
        if not self.enabled or self.ttl_seconds <= 0:
            return None

        cache_file = self._key_to_path(key)
        if not cache_file.exists():
            return None

        try:
            payload = json.loads(cache_file.read_text(encoding="utf-8"))
            created_at = float(payload["created_at"])
            body = str(payload["body"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.warning("Повреждённый файл кэша %s удалён: %s", cache_file.name, exc)
            cache_file.unlink(missing_ok=True)
            return None

        age = time.time() - created_at
        if age > self.ttl_seconds:
            logger.debug("Запись кэша устарела (%.1f c > %d c): %s", age, self.ttl_seconds, key)
            cache_file.unlink(missing_ok=True)
            return None

        logger.debug("Cache HIT (возраст %.1f c): %s", age, key)
        return body

    def set(self, key: str, body: str) -> None:
        """Сохранить тело ответа в кэш."""
        if not self.enabled or self.ttl_seconds <= 0:
            return

        self.directory.mkdir(parents=True, exist_ok=True)
        cache_file = self._key_to_path(key)
        payload = {
            "key": key,
            "created_at": time.time(),
            "body": body,
        }
        tmp_file = cache_file.with_suffix(".tmp")
        tmp_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp_file.replace(cache_file)
        logger.debug("Cache SET: %s", key)

    def clear(self) -> int:
        """Очистить все файлы кэша и вернуть количество удалённых записей."""
        if not self.directory.exists():
            return 0
        removed = 0
        for file_path in self.directory.glob("*.json"):
            file_path.unlink(missing_ok=True)
            removed += 1
        return removed
