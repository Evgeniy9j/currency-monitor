"""Тесты конфигурации, логирования, миграций и SQLite-репозитория."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest

from currency_monitor.config import load_settings
from currency_monitor.logging_config import setup_logging
from currency_monitor.models import CurrencyRatePoint
from currency_monitor.storage.database import Database
from currency_monitor.storage.migrations import MigrationRunner
from currency_monitor.storage.repository import RateRepository


def test_load_settings_from_yaml_and_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        """
app:
  name: "Custom Service"
  log_level: "WARNING"
database:
  path: "db/custom.sqlite"
http:
  timeout_seconds: 9
  max_retries: 4
telegram:
  enabled: false
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "env-token-123")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "424242")
    monkeypatch.setenv("TELEGRAM_ENABLED", "true")
    monkeypatch.setenv("CURRENCY_MONITOR_LOG_LEVEL", "DEBUG")

    settings = load_settings(cfg_file)
    assert settings.app.name == "Custom Service"
    assert settings.app.log_level == "DEBUG"
    assert settings.database.path == (tmp_path / "db" / "custom.sqlite").resolve()
    assert settings.http.timeout_seconds == 9.0
    assert settings.http.max_retries == 4
    assert settings.telegram.enabled is True
    assert settings.telegram.bot_token == "env-token-123"
    assert settings.telegram.chat_id == "424242"


def test_load_settings_env_overrides_for_http_cache_and_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        """
http:
  timeout_seconds: 15
  max_retries: 3
  backoff_factor: 1.5
cache:
  enabled: true
  directory: "data/cache"
sources:
  frankfurter:
    base_url: "https://api.frankfurter.dev/v1"
  cbr:
    html_url: "https://www.cbr.ru/currency_base/daily/"
    xml_url: "https://www.cbr.ru/scripts/XML_daily.asp"
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("CURRENCY_MONITOR_HTTP_TIMEOUT", "2.5")
    monkeypatch.setenv("CURRENCY_MONITOR_HTTP_RETRIES", "1")
    monkeypatch.setenv("CURRENCY_MONITOR_HTTP_BACKOFF", "0.25")
    monkeypatch.setenv("CURRENCY_MONITOR_CACHE_DIR", "tmp_cache")
    monkeypatch.setenv("CURRENCY_MONITOR_CACHE_ENABLED", "false")
    monkeypatch.setenv("CURRENCY_MONITOR_FRANKFURTER_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("CURRENCY_MONITOR_CBR_HTML_URL", "http://127.0.0.1:9/cbr")
    monkeypatch.setenv("CURRENCY_MONITOR_CBR_XML_URL", "http://127.0.0.1:9/xml")

    settings = load_settings(cfg_file)
    assert settings.http.timeout_seconds == 2.5
    assert settings.http.max_retries == 1
    assert settings.http.backoff_factor == 0.25
    assert settings.cache.enabled is False
    assert settings.cache.directory == (tmp_path / "tmp_cache").resolve()
    assert settings.sources.frankfurter.base_url == "http://127.0.0.1:9"
    assert settings.sources.cbr.html_url == "http://127.0.0.1:9/cbr"
    assert settings.sources.cbr.xml_url == "http://127.0.0.1:9/xml"


def test_setup_logging_creates_log_file(tmp_path: Path) -> None:
    log_file = tmp_path / "logs" / "app.log"
    logger = setup_logging(level="INFO", log_file=log_file)
    logger.info("Тестовое сообщение журнала")
    for handler in logger.handlers:
        handler.flush()
    assert log_file.exists()
    assert "Тестовое сообщение журнала" in log_file.read_text(encoding="utf-8")


def test_migrations_apply_and_are_idempotent(test_settings) -> None:
    db = Database(test_settings.database.path)
    runner = MigrationRunner(db, test_settings.database.migrations_dir)

    first_run = runner.apply_pending()
    assert len(first_run) == 2
    assert first_run[0].startswith("001_")
    assert first_run[1].startswith("002_")

    second_run = runner.apply_pending()
    assert second_run == []

    applied = runner.get_applied_migrations()
    assert [m.version for m in applied] == [1, 2]

    # Проверяем наличие всех 5 бизнес-таблиц + schema_migrations
    with db.connect() as conn:
        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    assert {"sources", "currencies", "exchange_rates", "fetch_logs", "alerts", "schema_migrations"} <= tables


def test_repository_add_currency_and_validation(initialized_repo: RateRepository) -> None:
    added = initialized_repo.add_currency("try", "Турецкая лира", symbol="₺", notes="Тест")
    assert added.code == "TRY"
    assert added.name == "Турецкая лира"
    assert added.symbol == "₺"
    assert added.notes == "Тест"

    fetched = initialized_repo.get_currency_by_code("TRY")
    assert fetched is not None
    assert fetched.code == "TRY"

    with pytest.raises(ValueError, match="ISO 4217"):
        initialized_repo.add_currency("US12", "Неверный код")


def test_repository_save_rates_upsert_and_dataframe(
    initialized_repo: RateRepository,
    sample_rate_points: list[CurrencyRatePoint],
) -> None:
    saved = initialized_repo.save_rates(sample_rate_points)
    assert saved == len(sample_rate_points)
    assert initialized_repo.count_rates("frankfurter") == len(sample_rate_points)

    # Повторное сохранение обновляет существующую запись без дубликатов
    updated = CurrencyRatePoint(
        source_code="frankfurter",
        currency_code="USD",
        base_currency="EUR",
        rate_date=date(2025, 10, 1),
        rate=1.2345,
        nominal=1,
    )
    initialized_repo.save_rates([updated])
    assert initialized_repo.count_rates("frankfurter") == len(sample_rate_points)

    df = initialized_repo.load_rates_dataframe(source_code="frankfurter", currencies=["USD"])
    assert len(df) == 20
    first_val = float(df.sort_values("rate_date").iloc[0]["rate"])
    assert first_val == pytest.approx(1.2345)


def test_repository_fetch_logs_and_alerts(initialized_repo: RateRepository) -> None:
    now = datetime(2025, 10, 10, 12, 0, 0)
    log_id = initialized_repo.log_fetch(
        source_code="frankfurter",
        started_at=now,
        finished_at=now,
        status="success",
        records_saved=12,
        from_cache=True,
    )
    assert log_id > 0
    logs = initialized_repo.get_recent_fetch_logs(limit=5)
    assert len(logs) == 1
    assert logs[0]["source_code"] == "frankfurter"
    assert logs[0]["from_cache"] == 1

    alert_id = initialized_repo.save_alert(
        source_code="frankfurter",
        currency_code="USD",
        rate_date=date(2025, 10, 12),
        rate=1.18,
        z_score=3.1,
        message="Аномальный скачок USD",
    )
    assert alert_id > 0
    unsent = initialized_repo.get_alerts(unsent_only=True)
    assert len(unsent) == 1
    initialized_repo.mark_alerts_sent([int(unsent[0]["id"])])
    assert initialized_repo.get_alerts(unsent_only=True) == []
