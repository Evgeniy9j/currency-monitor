"""Общие фикстуры pytest для модульных и интеграционных тестов."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from currency_monitor.config import (
    AnalyticsConfig,
    AppConfig,
    CacheConfig,
    DatabaseConfig,
    HttpConfig,
    Settings,
    TelegramConfig,
)
from currency_monitor.models import CurrencyRatePoint
from currency_monitor.storage.database import Database
from currency_monitor.storage.migrations import MigrationRunner
from currency_monitor.storage.repository import RateRepository

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS_DIR = PROJECT_ROOT / "migrations"


@pytest.fixture()
def test_settings(tmp_path: Path) -> Settings:
    """Настройки с изолированными путями в tmp_path и реальными миграциями проекта."""
    return Settings(
        project_root=tmp_path,
        app=AppConfig(name="Test Monitor", log_level="DEBUG", log_file=tmp_path / "logs" / "test.log"),
        database=DatabaseConfig(path=tmp_path / "data" / "test.db", migrations_dir=MIGRATIONS_DIR),
        http=HttpConfig(timeout_seconds=5.0, max_retries=3, backoff_factor=0.01),
        cache=CacheConfig(enabled=True, directory=tmp_path / "cache", ttl_seconds=3600),
        analytics=AnalyticsConfig(
            sma_short_window=5,
            sma_long_window=10,
            outlier_z_threshold=2.0,
            output_dir=tmp_path / "output",
        ),
        telegram=TelegramConfig(enabled=False, bot_token="", chat_id=""),
    )


@pytest.fixture()
def initialized_repo(test_settings: Settings) -> RateRepository:
    """Репозиторий с применёнными миграциями."""
    db = Database(test_settings.database.path)
    runner = MigrationRunner(db, test_settings.database.migrations_dir)
    runner.apply_pending()
    return RateRepository(db)


@pytest.fixture()
def sample_rate_points() -> list[CurrencyRatePoint]:
    """Синтетический набор курсов 6 валют за 20 дней с контролируемым выбросом по USD."""
    base_rates = {
        "USD": 1.08,
        "GBP": 0.85,
        "CNY": 7.80,
        "JPY": 162.0,
        "CHF": 0.96,
        "CAD": 1.47,
    }
    start = date(2025, 10, 1)
    points: list[CurrencyRatePoint] = []
    for day_idx in range(20):
        current_day = start + timedelta(days=day_idx)
        wave = 0.002 * ((day_idx % 5) - 2)
        for code, base_val in base_rates.items():
            multiplier = 1.0 + wave + (0.001 * day_idx)
            # Искусственный выброс на 12-й день для USD (+8%)
            if code == "USD" and day_idx == 12:
                multiplier *= 1.08
            # Обратная корреляция для JPY
            if code == "JPY":
                multiplier = 1.0 - wave - (0.0008 * day_idx)
            points.append(
                CurrencyRatePoint(
                    source_code="frankfurter",
                    currency_code=code,
                    base_currency="EUR",
                    rate_date=current_day,
                    rate=round(base_val * multiplier, 6),
                    nominal=1,
                )
            )
    return points
