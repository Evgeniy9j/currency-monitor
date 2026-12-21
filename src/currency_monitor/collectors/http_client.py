"""HTTP-клиент с повторными попытками, таймаутами и TTL-кэшированием."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import requests

from currency_monitor.collectors.cache import FileCache
from currency_monitor.collectors.exceptions import NetworkError, RequestTimeoutError

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


@dataclass(frozen=True)
class HttpResponse:
    """Результат HTTP-запроса."""

    url: str
    status_code: int
    text: str
    from_cache: bool = False


class HttpClient:
    """Надёжный HTTP-клиент с экспоненциальной задержкой retry и кэшированием."""

    def __init__(
        self,
        timeout_seconds: float = 15.0,
        max_retries: int = 3,
        backoff_factor: float = 1.5,
        user_agent: str = "CurrencyMonitor/1.0",
        cache: FileCache | None = None,
        session: requests.Session | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.timeout_seconds = float(timeout_seconds)
        self.max_retries = max(1, int(max_retries))
        self.backoff_factor = float(backoff_factor)
        self.cache = cache
        self.sleep_fn = sleep_fn
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", user_agent)

    @staticmethod
    def _build_cache_key(url: str, params: dict[str, Any] | None) -> str:
        if not params:
            return url
        sorted_items = sorted((str(k), str(v)) for k, v in params.items())
        return f"{url}?{urlencode(sorted_items)}"

    def get_text(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        use_cache: bool = True,
        encoding: str | None = None,
    ) -> HttpResponse:
        """Выполнить GET-запрос с кэшированием и повторными попытками при сбоях."""
        cache_key = self._build_cache_key(url, params)

        if use_cache and self.cache is not None:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return HttpResponse(url=cache_key, status_code=200, text=cached, from_cache=True)

        last_error: Exception | None = None

        for attempt in range(1, self.max_retries + 1):
            try:
                logger.debug("HTTP GET %s (попытка %d/%d)", cache_key, attempt, self.max_retries)
                response = self.session.get(url, params=params, timeout=self.timeout_seconds)

                if response.status_code in _RETRYABLE_STATUS_CODES:
                    raise NetworkError(
                        f"Временная HTTP-ошибка {response.status_code} от {url}"
                    )

                if response.status_code >= 400:
                    raise NetworkError(
                        f"HTTP-ошибка {response.status_code} при запросе {url}: {response.text[:200]}"
                    )

                if encoding:
                    response.encoding = encoding
                elif not response.encoding:
                    response.encoding = "utf-8"

                text = response.text
                if use_cache and self.cache is not None:
                    self.cache.set(cache_key, text)

                return HttpResponse(
                    url=cache_key,
                    status_code=response.status_code,
                    text=text,
                    from_cache=False,
                )

            except requests.exceptions.Timeout as exc:
                last_error = RequestTimeoutError(
                    f"Таймаут ({self.timeout_seconds} с) при обращении к {url}"
                )
                logger.warning("Попытка %d/%d завершилась таймаутом: %s", attempt, self.max_retries, exc)

            except requests.exceptions.RequestException as exc:
                last_error = NetworkError(f"Сбой сети при обращении к {url}: {exc}")
                logger.warning("Попытка %d/%d завершилась сетевой ошибкой: %s", attempt, self.max_retries, exc)

            except NetworkError as exc:
                last_error = exc
                # Повторяем только для временных статусов (429/5xx)
                if "Временная HTTP-ошибка" not in str(exc):
                    raise
                logger.warning("Попытка %d/%d получила временную ошибку: %s", attempt, self.max_retries, exc)

            if attempt < self.max_retries:
                delay = self.backoff_factor * (2 ** (attempt - 1))
                logger.info("Повторный запрос через %.2f с...", delay)
                self.sleep_fn(delay)

        assert last_error is not None
        raise last_error
