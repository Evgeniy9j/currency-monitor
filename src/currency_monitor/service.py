"""Сервисный фасад, связывающий сбор данных, хранение, аналитику, экспорт и уведомления."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from currency_monitor.analytics.analyzer import AnalysisReport, CurrencyAnalyzer
from currency_monitor.analytics.charts import ChartGenerator
from currency_monitor.collectors.cache import FileCache
from currency_monitor.collectors.cbr import CbrCollector
from currency_monitor.collectors.exceptions import CollectorError
from currency_monitor.collectors.frankfurter import FrankfurterCollector
from currency_monitor.collectors.http_client import HttpClient
from currency_monitor.config import Settings
from currency_monitor.models import CurrencyRecord, SourceRecord
from currency_monitor.notifier import NotificationResult, TelegramNotifier
from currency_monitor.storage.database import Database
from currency_monitor.storage.migrations import AppliedMigration, MigrationRunner
from currency_monitor.storage.repository import RateRepository

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FetchSummary:
    """Сводный результат обновления одного источника данных."""

    source_code: str
    status: str
    records_saved: int
    from_cache: bool
    error_message: str | None = None


class MonitoringService:
    """Главный оркестратор бизнес-логики сервиса мониторинга валют."""

    def __init__(
        self,
        settings: Settings,
        http_client: HttpClient | None = None,
        notifier: TelegramNotifier | None = None,
    ) -> None:
        self.settings = settings
        self.db = Database(settings.database.path)
        self.migrations = MigrationRunner(self.db, settings.database.migrations_dir)
        self.repo = RateRepository(self.db)

        cache = FileCache(
            directory=settings.cache.directory,
            ttl_seconds=settings.cache.ttl_seconds,
            enabled=settings.cache.enabled,
        )
        self.http_client = http_client or HttpClient(
            timeout_seconds=settings.http.timeout_seconds,
            max_retries=settings.http.max_retries,
            backoff_factor=settings.http.backoff_factor,
            user_agent=settings.http.user_agent,
            cache=cache,
        )
        self.frankfurter = FrankfurterCollector(
            http_client=self.http_client,
            base_url=settings.sources.frankfurter.base_url,
            base_currency=settings.sources.frankfurter.base_currency,
        )
        self.cbr = CbrCollector(
            http_client=self.http_client,
            mode=settings.sources.cbr.mode,
            html_url=settings.sources.cbr.html_url,
            xml_url=settings.sources.cbr.xml_url,
            base_currency=settings.sources.cbr.base_currency,
        )
        self.analyzer = CurrencyAnalyzer(
            sma_short_window=settings.analytics.sma_short_window,
            sma_long_window=settings.analytics.sma_long_window,
            outlier_z_threshold=settings.analytics.outlier_z_threshold,
        )
        self.charts = ChartGenerator()
        self.notifier = notifier or TelegramNotifier(
            config=settings.telegram,
            timeout_seconds=settings.http.timeout_seconds,
        )

    def init_database(self) -> list[str]:
        """Применить все новые SQL-миграции."""
        return self.migrations.apply_pending()

    def get_applied_migrations(self) -> list[AppliedMigration]:
        return self.migrations.get_applied_migrations()

    def add_currency(self, code: str, name: str, symbol: str = "", notes: str = "") -> CurrencyRecord:
        self.init_database()
        return self.repo.add_currency(code=code, name=name, symbol=symbol, notes=notes, is_active=True)

    def list_currencies(self, active_only: bool = False) -> list[CurrencyRecord]:
        self.init_database()
        return self.repo.list_currencies(active_only=active_only)

    def list_sources(self) -> list[SourceRecord]:
        self.init_database()
        return self.repo.list_sources()

    def fetch_data(
        self,
        source: str = "all",
        start_date: date | None = None,
        end_date: date | None = None,
        days: int | None = None,
        use_cache: bool = True,
        cbr_mode: str | None = None,
    ) -> list[FetchSummary]:
        """Собрать курсы валют из выбранных источников и сохранить в SQLite."""
        self.init_database()
        active_currencies = [c.code for c in self.repo.list_currencies(active_only=True)]
        if not active_currencies:
            active_currencies = list(self.settings.default_currencies)

        today = date.today()
        resolved_end = end_date or today
        if start_date is not None:
            resolved_start = start_date
        elif days is not None and days > 1:
            resolved_start = resolved_end - timedelta(days=days - 1)
        else:
            resolved_start = resolved_end

        requested = source.lower().strip()
        summaries: list[FetchSummary] = []

        if requested in {"all", "frankfurter"} and self.settings.sources.frankfurter.enabled:
            summaries.append(
                self._fetch_frankfurter(
                    currencies=active_currencies,
                    start_date=resolved_start,
                    end_date=resolved_end,
                    use_cache=use_cache,
                )
            )

        if requested in {"all", "cbr", "cbr_html", "cbr_xml"} and self.settings.sources.cbr.enabled:
            mode = cbr_mode or ("xml" if requested == "cbr_xml" else ("html" if requested == "cbr_html" else self.settings.sources.cbr.mode))
            summaries.append(
                self._fetch_cbr(
                    mode=mode,
                    currencies=active_currencies,
                    start_date=resolved_start,
                    end_date=resolved_end,
                    use_cache=use_cache,
                )
            )

        if not summaries:
            raise ValueError(f"Неизвестный или отключённый источник: {source!r}")
        return summaries

    def _fetch_frankfurter(
        self,
        currencies: list[str],
        start_date: date,
        end_date: date,
        use_cache: bool,
    ) -> FetchSummary:
        started_at = datetime.now()
        try:
            if start_date == end_date and end_date >= date.today():
                result = self.frankfurter.fetch_latest(currencies=currencies, use_cache=use_cache)
            else:
                result = self.frankfurter.fetch_range(
                    start_date=start_date,
                    end_date=end_date,
                    currencies=currencies,
                    use_cache=use_cache,
                )
            saved = self.repo.save_rates(result.rates)
            self.repo.log_fetch(
                source_code=self.frankfurter.SOURCE_CODE,
                started_at=started_at,
                finished_at=datetime.now(),
                status="success",
                records_saved=saved,
                from_cache=result.from_cache,
            )
            return FetchSummary(
                source_code=self.frankfurter.SOURCE_CODE,
                status="success",
                records_saved=saved,
                from_cache=result.from_cache,
            )
        except (CollectorError, ValueError) as exc:
            logger.error("Ошибка сбора данных Frankfurter: %s", exc)
            self.repo.log_fetch(
                source_code=self.frankfurter.SOURCE_CODE,
                started_at=started_at,
                finished_at=datetime.now(),
                status="error",
                records_saved=0,
                from_cache=False,
                error_message=str(exc),
            )
            return FetchSummary(
                source_code=self.frankfurter.SOURCE_CODE,
                status="error",
                records_saved=0,
                from_cache=False,
                error_message=str(exc),
            )

    def _fetch_cbr(
        self,
        mode: str,
        currencies: list[str],
        start_date: date,
        end_date: date,
        use_cache: bool,
    ) -> FetchSummary:
        collector = CbrCollector(
            http_client=self.http_client,
            mode=mode,
            html_url=self.settings.sources.cbr.html_url,
            xml_url=self.settings.sources.cbr.xml_url,
            base_currency=self.settings.sources.cbr.base_currency,
        )
        started_at = datetime.now()
        try:
            result = collector.fetch_range(
                start_date=start_date,
                end_date=end_date,
                currencies=currencies,
                use_cache=use_cache,
            )
            saved = self.repo.save_rates(result.rates)
            self.repo.log_fetch(
                source_code=collector.source_code,
                started_at=started_at,
                finished_at=datetime.now(),
                status="success",
                records_saved=saved,
                from_cache=result.from_cache,
            )
            return FetchSummary(
                source_code=collector.source_code,
                status="success",
                records_saved=saved,
                from_cache=result.from_cache,
            )
        except (CollectorError, ValueError) as exc:
            logger.error("Ошибка сбора данных ЦБ РФ (%s): %s", mode, exc)
            self.repo.log_fetch(
                source_code=collector.source_code,
                started_at=started_at,
                finished_at=datetime.now(),
                status="error",
                records_saved=0,
                from_cache=False,
                error_message=str(exc),
            )
            return FetchSummary(
                source_code=collector.source_code,
                status="error",
                records_saved=0,
                from_cache=False,
                error_message=str(exc),
            )

    def analyze(
        self,
        source_code: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        currencies: list[str] | None = None,
        save_alerts: bool = True,
    ) -> AnalysisReport:
        """Провести анализ курсов валют из БД и при необходимости сохранить выбросы в alerts."""
        self.init_database()
        df = self.repo.load_rates_dataframe(
            source_code=source_code,
            currencies=currencies,
            start_date=start_date,
            end_date=end_date,
        )
        report = self.analyzer.analyze(df, source_code=source_code)

        if save_alerts and report.outliers:
            for o in report.outliers:
                msg = (
                    f"Выброс {o.currency_code} ({report.source_code}) за {o.rate_date.isoformat()}: "
                    f"курс={o.rate:.4f}, изм.={o.daily_return_pct:+.2f}%, z={o.z_score:+.2f}"
                )
                self.repo.save_alert(
                    source_code=report.source_code,
                    currency_code=o.currency_code,
                    rate_date=o.rate_date,
                    rate=o.rate,
                    z_score=o.z_score,
                    message=msg,
                )

        return report

    def generate_charts(
        self,
        source_code: str | None = None,
        output_dir: Path | str | None = None,
        focus_currency: str | None = None,
    ) -> list[Path]:
        """Построить 3 графика matplotlib по данным из БД."""
        report = self.analyze(source_code=source_code, save_alerts=False)
        target_dir = Path(output_dir) if output_dir else (self.settings.analytics.output_dir / "charts")
        return self.charts.generate_all(report=report, output_dir=target_dir, focus_currency=focus_currency)

    def export_report(
        self,
        output_path: Path | str,
        fmt: str = "json",
        source_code: str | None = None,
    ) -> Path:
        """Экспортировать аналитический отчёт или сырые данные в JSON / CSV."""
        self.init_database()
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        normalized_fmt = fmt.lower().strip()

        if normalized_fmt == "json":
            report = self.analyze(source_code=source_code, save_alerts=False)
            target.write_text(
                json.dumps(report.to_dict(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            logger.info("Отчёт экспортирован в JSON: %s", target)
            return target

        if normalized_fmt == "csv":
            df = self.repo.load_rates_dataframe(source_code=source_code)
            if df.empty:
                raise ValueError("Нет данных для экспорта в CSV")
            df.to_csv(target, index=False, encoding="utf-8-sig")
            logger.info("Данные курсов экспортированы в CSV (%d строк): %s", len(df), target)
            return target

        raise ValueError(f"Неподдерживаемый формат экспорта: {fmt!r} (допустимы 'json' или 'csv')")

    def send_telegram_report(
        self,
        source_code: str | None = None,
        dry_run: bool = False,
    ) -> NotificationResult:
        """Сформировать аналитическую сводку и отправить уведомление в Telegram."""
        report = self.analyze(source_code=source_code, save_alerts=True)
        message = self.notifier.format_report_message(report)
        result = self.notifier.send_message(message, dry_run=dry_run)

        if result.sent:
            unsent = self.repo.get_alerts(unsent_only=True, limit=100)
            self.repo.mark_alerts_sent([int(a["id"]) for a in unsent])

        return result
