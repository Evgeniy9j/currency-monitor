"""Планировщик регулярного сбора данных, анализа и отправки уведомлений."""

from __future__ import annotations

import logging
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass
from types import FrameType

import schedule

from currency_monitor.service import MonitoringService

logger = logging.getLogger(__name__)


@dataclass
class SchedulerRunStats:
    """Статистика одного цикла выполнения задачи планировщика."""

    sources_succeeded: int
    sources_failed: int
    total_records_saved: int
    notification_sent: bool


class MonitoringScheduler:
    """Запуск обновления курсов и аналитики по расписанию (ежедневно или по интервалу)."""

    def __init__(
        self,
        service: MonitoringService,
        source: str = "all",
        lookback_days: int = 30,
        notify: bool = True,
        dry_run_notify: bool = False,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.service = service
        self.source = source
        self.lookback_days = max(1, int(lookback_days))
        self.notify = notify
        self.dry_run_notify = dry_run_notify
        self.sleep_fn = sleep_fn
        self._running = False

    def run_job(self) -> SchedulerRunStats:
        """Выполнить один полный цикл: сбор данных -> анализ -> графики -> Telegram."""
        logger.info("Запуск планового цикла мониторинга (источник=%s, дней=%d)...", self.source, self.lookback_days)
        summaries = self.service.fetch_data(source=self.source, days=self.lookback_days, use_cache=True)

        succeeded = sum(1 for s in summaries if s.status == "success")
        failed = sum(1 for s in summaries if s.status != "success")
        total_saved = sum(s.records_saved for s in summaries)

        notification_sent = False
        if succeeded > 0:
            first_ok_source = next(s.source_code for s in summaries if s.status == "success")
            try:
                self.service.generate_charts(source_code=first_ok_source)
            except Exception as exc:
                logger.warning("Не удалось обновить графики в плановом цикле: %s", exc)

            if self.notify:
                res = self.service.send_telegram_report(
                    source_code=first_ok_source,
                    dry_run=self.dry_run_notify,
                )
                notification_sent = res.sent

        logger.info(
            "Плановый цикл завершён: успешно=%d, ошибок=%d, сохранено записей=%d, telegram=%s",
            succeeded,
            failed,
            total_saved,
            notification_sent,
        )
        return SchedulerRunStats(
            sources_succeeded=succeeded,
            sources_failed=failed,
            total_records_saved=total_saved,
            notification_sent=notification_sent,
        )

    def start(
        self,
        daily_time: str | None = None,
        interval_minutes: int | None = None,
        run_immediately: bool = True,
        max_ticks: int | None = None,
    ) -> None:
        """Запустить цикл планировщика с корректной обработкой SIGINT/SIGTERM."""
        scheduler = schedule.Scheduler()
        if interval_minutes is not None and interval_minutes > 0:
            scheduler.every(interval_minutes).minutes.do(self.run_job)
            logger.info("Планировщик настроен: каждые %d мин.", interval_minutes)
        else:
            time_str = daily_time or self.service.settings.scheduler.daily_time
            scheduler.every().day.at(time_str).do(self.run_job)
            logger.info("Планировщик настроен: ежедневно в %s.", time_str)

        self._running = True

        def _handle_stop(signum: int, _frame: FrameType | None) -> None:
            logger.info("Получен сигнал %d — остановка планировщика.", signum)
            self._running = False

        try:
            signal.signal(signal.SIGINT, _handle_stop)
            signal.signal(signal.SIGTERM, _handle_stop)
        except ValueError:
            # Сигналы доступны только в главном потоке
            pass

        if run_immediately:
            self.run_job()

        ticks = 0
        while self._running:
            scheduler.run_pending()
            ticks += 1
            if max_ticks is not None and ticks >= max_ticks:
                break
            self.sleep_fn(1.0)
