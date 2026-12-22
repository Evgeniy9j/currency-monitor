"""Загрузка и валидация конфигурации приложения."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv


@dataclass(frozen=True)
class AppConfig:
    name: str = "Currency Monitor Service"
    log_level: str = "INFO"
    log_file: Path = Path("logs/currency_monitor.log")


@dataclass(frozen=True)
class DatabaseConfig:
    path: Path = Path("data/currency_monitor.db")
    migrations_dir: Path = Path("migrations")


@dataclass(frozen=True)
class HttpConfig:
    timeout_seconds: float = 15.0
    max_retries: int = 3
    backoff_factor: float = 1.5
    user_agent: str = "CurrencyMonitor/1.0"


@dataclass(frozen=True)
class CacheConfig:
    enabled: bool = True
    directory: Path = Path("data/cache")
    ttl_seconds: int = 3600


@dataclass(frozen=True)
class FrankfurterSourceConfig:
    enabled: bool = True
    base_url: str = "https://api.frankfurter.dev/v1"
    base_currency: str = "EUR"


@dataclass(frozen=True)
class CbrSourceConfig:
    enabled: bool = True
    mode: str = "html"
    html_url: str = "https://www.cbr.ru/currency_base/daily/"
    xml_url: str = "https://www.cbr.ru/scripts/XML_daily.asp"
    base_currency: str = "RUB"


@dataclass(frozen=True)
class SourcesConfig:
    frankfurter: FrankfurterSourceConfig = field(default_factory=FrankfurterSourceConfig)
    cbr: CbrSourceConfig = field(default_factory=CbrSourceConfig)


@dataclass(frozen=True)
class AnalyticsConfig:
    sma_short_window: int = 7
    sma_long_window: int = 14
    outlier_z_threshold: float = 2.0
    output_dir: Path = Path("output")


@dataclass(frozen=True)
class TelegramConfig:
    enabled: bool = False
    bot_token: str = ""
    chat_id: str = ""
    api_base_url: str = "https://api.telegram.org"


@dataclass(frozen=True)
class SchedulerConfig:
    daily_time: str = "09:30"
    interval_minutes: int = 60
    lookback_days: int = 30
    notify_on_run: bool = True


@dataclass(frozen=True)
class Settings:
    """Корневая конфигурация сервиса мониторинга валют."""

    project_root: Path
    app: AppConfig = field(default_factory=AppConfig)
    database: DatabaseConfig = field(default_factory=DatabaseConfig)
    http: HttpConfig = field(default_factory=HttpConfig)
    cache: CacheConfig = field(default_factory=CacheConfig)
    sources: SourcesConfig = field(default_factory=SourcesConfig)
    default_currencies: tuple[str, ...] = ("USD", "EUR", "GBP", "CNY", "JPY", "CHF", "CAD")
    analytics: AnalyticsConfig = field(default_factory=AnalyticsConfig)
    telegram: TelegramConfig = field(default_factory=TelegramConfig)
    scheduler: SchedulerConfig = field(default_factory=SchedulerConfig)


def _resolve_path(base: Path, raw_path: str | Path) -> Path:
    path = Path(raw_path)
    return path if path.is_absolute() else (base / path).resolve()


def _parse_bool(value: str | bool | None, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return float(default)
    try:
        return float(raw)
    except ValueError:
        return float(default)


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return int(default)
    try:
        return int(raw)
    except ValueError:
        return int(default)


def load_settings(config_path: str | Path | None = None) -> Settings:
    """Загрузить настройки из YAML-файла с переопределением через переменные окружения."""
    load_dotenv()

    resolved_config = Path(config_path) if config_path else Path("config.yaml")
    if not resolved_config.is_absolute():
        resolved_config = resolved_config.resolve()

    project_root = resolved_config.parent if resolved_config.exists() else Path.cwd().resolve()
    raw: dict[str, Any] = {}
    if resolved_config.exists():
        with resolved_config.open("r", encoding="utf-8") as fh:
            loaded = yaml.safe_load(fh)
            if isinstance(loaded, dict):
                raw = loaded

    app_raw = raw.get("app", {}) or {}
    db_raw = raw.get("database", {}) or {}
    http_raw = raw.get("http", {}) or {}
    cache_raw = raw.get("cache", {}) or {}
    sources_raw = raw.get("sources", {}) or {}
    frank_raw = sources_raw.get("frankfurter", {}) or {}
    cbr_raw = sources_raw.get("cbr", {}) or {}
    currencies_raw = raw.get("currencies", {}) or {}
    analytics_raw = raw.get("analytics", {}) or {}
    tg_raw = raw.get("telegram", {}) or {}
    sched_raw = raw.get("scheduler", {}) or {}

    log_level = os.getenv("CURRENCY_MONITOR_LOG_LEVEL", str(app_raw.get("log_level", "INFO"))).upper()
    db_path_str = os.getenv("CURRENCY_MONITOR_DB_PATH", str(db_raw.get("path", "data/currency_monitor.db")))
    http_timeout = _env_float("CURRENCY_MONITOR_HTTP_TIMEOUT", float(http_raw.get("timeout_seconds", 15.0)))
    http_retries = _env_int("CURRENCY_MONITOR_HTTP_RETRIES", int(http_raw.get("max_retries", 3)))
    http_backoff = _env_float("CURRENCY_MONITOR_HTTP_BACKOFF", float(http_raw.get("backoff_factor", 1.5)))
    cache_dir_str = os.getenv("CURRENCY_MONITOR_CACHE_DIR", str(cache_raw.get("directory", "data/cache")))
    cache_enabled = _parse_bool(
        os.getenv("CURRENCY_MONITOR_CACHE_ENABLED"), bool(cache_raw.get("enabled", True))
    )
    frankfurter_url = os.getenv(
        "CURRENCY_MONITOR_FRANKFURTER_URL", str(frank_raw.get("base_url", "https://api.frankfurter.dev/v1"))
    )
    cbr_html_url = os.getenv(
        "CURRENCY_MONITOR_CBR_HTML_URL", str(cbr_raw.get("html_url", "https://www.cbr.ru/currency_base/daily/"))
    )
    cbr_xml_url = os.getenv(
        "CURRENCY_MONITOR_CBR_XML_URL", str(cbr_raw.get("xml_url", "https://www.cbr.ru/scripts/XML_daily.asp"))
    )

    tg_token = os.getenv("TELEGRAM_BOT_TOKEN", str(tg_raw.get("bot_token", "")))
    tg_chat_id = os.getenv("TELEGRAM_CHAT_ID", str(tg_raw.get("chat_id", "")))
    tg_enabled_env = os.getenv("TELEGRAM_ENABLED")
    tg_enabled = _parse_bool(tg_enabled_env, bool(tg_raw.get("enabled", False)))

    default_currencies_list = currencies_raw.get("default") or ["USD", "EUR", "GBP", "CNY", "JPY", "CHF"]
    default_currencies = tuple(str(code).upper().strip() for code in default_currencies_list if str(code).strip())

    return Settings(
        project_root=project_root,
        app=AppConfig(
            name=str(app_raw.get("name", "Currency Monitor Service")),
            log_level=log_level,
            log_file=_resolve_path(project_root, str(app_raw.get("log_file", "logs/currency_monitor.log"))),
        ),
        database=DatabaseConfig(
            path=_resolve_path(project_root, db_path_str),
            migrations_dir=_resolve_path(project_root, str(db_raw.get("migrations_dir", "migrations"))),
        ),
        http=HttpConfig(
            timeout_seconds=http_timeout,
            max_retries=http_retries,
            backoff_factor=http_backoff,
            user_agent=str(http_raw.get("user_agent", "CurrencyMonitor/1.0")),
        ),
        cache=CacheConfig(
            enabled=cache_enabled,
            directory=_resolve_path(project_root, cache_dir_str),
            ttl_seconds=int(cache_raw.get("ttl_seconds", 3600)),
        ),
        sources=SourcesConfig(
            frankfurter=FrankfurterSourceConfig(
                enabled=bool(frank_raw.get("enabled", True)),
                base_url=str(frankfurter_url).rstrip("/"),
                base_currency=str(frank_raw.get("base_currency", "EUR")).upper(),
            ),
            cbr=CbrSourceConfig(
                enabled=bool(cbr_raw.get("enabled", True)),
                mode=str(cbr_raw.get("mode", "html")).lower(),
                html_url=str(cbr_html_url),
                xml_url=str(cbr_xml_url),
                base_currency=str(cbr_raw.get("base_currency", "RUB")).upper(),
            ),
        ),
        default_currencies=default_currencies,
        analytics=AnalyticsConfig(
            sma_short_window=int(analytics_raw.get("sma_short_window", 7)),
            sma_long_window=int(analytics_raw.get("sma_long_window", 14)),
            outlier_z_threshold=float(analytics_raw.get("outlier_z_threshold", 2.0)),
            output_dir=_resolve_path(project_root, str(analytics_raw.get("output_dir", "output"))),
        ),
        telegram=TelegramConfig(
            enabled=tg_enabled,
            bot_token=tg_token,
            chat_id=tg_chat_id,
            api_base_url=str(tg_raw.get("api_base_url", "https://api.telegram.org")).rstrip("/"),
        ),
        scheduler=SchedulerConfig(
            daily_time=str(sched_raw.get("daily_time", "09:30")),
            interval_minutes=int(sched_raw.get("interval_minutes", 60)),
            lookback_days=int(sched_raw.get("lookback_days", 30)),
            notify_on_run=bool(sched_raw.get("notify_on_run", True)),
        ),
    )
