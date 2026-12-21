"""Тесты Telegram-уведомлений и планировщика расписания."""

from __future__ import annotations

from unittest.mock import MagicMock

import requests

from currency_monitor.analytics.analyzer import CurrencyAnalyzer
from currency_monitor.config import TelegramConfig
from currency_monitor.models import CurrencyRatePoint
from currency_monitor.notifier import TelegramNotifier
from currency_monitor.scheduler import MonitoringScheduler
from currency_monitor.service import FetchSummary, MonitoringService
from currency_monitor.storage.repository import RateRepository


def test_telegram_notifier_dry_run_unconfigured_success_and_error(
    initialized_repo: RateRepository,
    sample_rate_points: list[CurrencyRatePoint],
) -> None:
    initialized_repo.save_rates(sample_rate_points)
    df = initialized_repo.load_rates_dataframe(source_code="frankfurter")
    report = CurrencyAnalyzer().analyze(df)

    # Dry-run
    notifier_empty = TelegramNotifier(TelegramConfig(enabled=False, bot_token="", chat_id=""))
    msg = notifier_empty.format_report_message(report)
    assert "Мониторинг курсов валют" in msg
    dry = notifier_empty.send_message(msg, dry_run=True)
    assert dry.dry_run is True
    assert dry.sent is False

    # Не заданы токен/chat_id
    unconf = notifier_empty.send_message(msg, dry_run=False)
    assert unconf.sent is False
    assert unconf.error is not None

    # Успешная отправка через мок Telegram API
    session = MagicMock(spec=requests.Session)
    ok_resp = MagicMock()
    ok_resp.status_code = 200
    ok_resp.json.return_value = {"ok": True, "result": {"message_id": 101}}
    session.post.return_value = ok_resp

    notifier_ok = TelegramNotifier(
        TelegramConfig(enabled=True, bot_token="123:ABC", chat_id="999"),
        session=session,
    )
    res_ok = notifier_ok.send_message(msg, dry_run=False)
    assert res_ok.sent is True
    assert res_ok.error is None

    # Ошибка сети при отправке
    session.post.side_effect = requests.exceptions.ConnectionError("network down")
    res_err = notifier_ok.send_message(msg, dry_run=False)
    assert res_err.sent is False
    assert "Сбой при отправке" in (res_err.error or "")


def test_scheduler_run_job_and_start_loop(test_settings, sample_rate_points: list[CurrencyRatePoint]) -> None:
    service = MonitoringService(test_settings)
    service.init_database()
    service.repo.save_rates(sample_rate_points)

    # Подменяем сетевой fetch_data на локальный успешный результат
    service.fetch_data = MagicMock(  # type: ignore[method-assign]
        return_value=[
            FetchSummary(source_code="frankfurter", status="success", records_saved=len(sample_rate_points), from_cache=True)
        ]
    )

    scheduler = MonitoringScheduler(
        service=service,
        source="frankfurter",
        lookback_days=20,
        notify=True,
        dry_run_notify=True,
        sleep_fn=lambda _: None,
    )
    stats = scheduler.run_job()
    assert stats.sources_succeeded == 1
    assert stats.sources_failed == 0
    assert stats.total_records_saved == len(sample_rate_points)

    # Проверяем запуск цикла с ограничением max_ticks
    scheduler.start(interval_minutes=60, run_immediately=False, max_ticks=2)
