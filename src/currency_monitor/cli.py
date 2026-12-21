"""Интерфейс командной строки (CLI) на базе Click."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import click

from currency_monitor.config import load_settings
from currency_monitor.logging_config import setup_logging
from currency_monitor.scheduler import MonitoringScheduler
from currency_monitor.service import MonitoringService


def _parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise click.BadParameter(f"Ожидается дата в формате YYYY-MM-DD, получено: {value!r}") from exc


@click.group()
@click.option(
    "--config",
    "config_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=Path("config.yaml"),
    show_default=True,
    help="Путь к YAML-файлу конфигурации.",
)
@click.option(
    "--log-level",
    type=click.Choice(["DEBUG", "INFO", "WARNING", "ERROR"], case_sensitive=False),
    default=None,
    help="Переопределить уровень логирования.",
)
@click.pass_context
def cli(ctx: click.Context, config_path: Path, log_level: str | None) -> None:
    """Сервис мониторинга курсов валют (Frankfurter API + ЦБ РФ)."""
    settings = load_settings(config_path)
    setup_logging(level=log_level or settings.app.log_level, log_file=settings.app.log_file)
    ctx.obj = MonitoringService(settings)


@cli.command("init-db")
@click.pass_obj
def init_db_cmd(service: MonitoringService) -> None:
    """Инициализировать SQLite и применить все SQL-миграции."""
    applied = service.init_database()
    if applied:
        click.echo(f"Применены миграции: {', '.join(applied)}")
    else:
        click.echo("База данных актуальна — новых миграций нет.")
    click.echo(f"Файл БД: {service.settings.database.path}")


@cli.command("add-currency")
@click.argument("code")
@click.option("--name", required=True, help="Название валюты (например, 'Турецкая лира').")
@click.option("--symbol", default="", help="Символ валюты (например, '₺').")
@click.option("--notes", default="", help="Заметка о валюте.")
@click.pass_obj
def add_currency_cmd(service: MonitoringService, code: str, name: str, symbol: str, notes: str) -> None:
    """Добавить валюту (объект мониторинга) в базу данных."""
    try:
        rec = service.add_currency(code=code, name=name, symbol=symbol, notes=notes)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Валюта добавлена/обновлена: {rec.code} — {rec.name} ({rec.symbol or '-'})")


@cli.command("list-currencies")
@click.option("--all", "show_all", is_flag=True, help="Показать также неактивные валюты.")
@click.pass_obj
def list_currencies_cmd(service: MonitoringService, show_all: bool) -> None:
    """Показать отслеживаемые валюты, источники и применённые миграции."""
    currencies = service.list_currencies(active_only=not show_all)
    sources = service.list_sources()
    migrations = service.get_applied_migrations()

    click.echo("Отслеживаемые валюты:")
    for c in currencies:
        status = "active" if c.is_active else "inactive"
        click.echo(f"  - {c.code:3s} | {c.name:<22s} | {c.symbol:<4s} | {status}")

    click.echo("\nИсточники данных:")
    for s in sources:
        cnt = service.repo.count_rates(s.code)
        click.echo(f"  - {s.code:<12s} ({s.source_type:<4s}, база {s.base_currency}) | записей: {cnt}")

    click.echo(f"\nПрименённые миграции ({len(migrations)}):")
    for m in migrations:
        click.echo(f"  - v{m.version:03d}: {m.filename} ({m.applied_at})")


@cli.command("fetch")
@click.option(
    "--source",
    type=click.Choice(["all", "frankfurter", "cbr", "cbr_html", "cbr_xml"], case_sensitive=False),
    default="all",
    show_default=True,
    help="Источник данных для обновления.",
)
@click.option("--days", type=int, default=None, help="Загрузить историю за последние N дней.")
@click.option("--start-date", "start_date_str", default=None, help="Дата начала периода (YYYY-MM-DD).")
@click.option("--end-date", "end_date_str", default=None, help="Дата окончания периода (YYYY-MM-DD).")
@click.option("--no-cache", is_flag=True, help="Игнорировать локальный кэш HTTP-ответов.")
@click.pass_obj
def fetch_cmd(
    service: MonitoringService,
    source: str,
    days: int | None,
    start_date_str: str | None,
    end_date_str: str | None,
    no_cache: bool,
) -> None:
    """Обновить курсы валют из Frankfurter API и/или ЦБ РФ."""
    start_d = _parse_iso_date(start_date_str)
    end_d = _parse_iso_date(end_date_str)
    summaries = service.fetch_data(
        source=source,
        start_date=start_d,
        end_date=end_d,
        days=days,
        use_cache=not no_cache,
    )
    has_error = False
    for item in summaries:
        if item.status == "success":
            cache_note = "из кэша" if item.from_cache else "из сети"
            click.echo(f"[OK] {item.source_code}: сохранено {item.records_saved} записей ({cache_note})")
        else:
            has_error = True
            click.echo(f"[ERROR] {item.source_code}: {item.error_message}", err=True)

    if has_error and all(s.status != "success" for s in summaries):
        raise click.ClickException("Не удалось загрузить данные ни из одного источника.")


@cli.command("analyze")
@click.option("--source", default=None, help="Код источника (frankfurter, cbr_html, cbr_xml).")
@click.option("--start-date", "start_date_str", default=None, help="Начало периода (YYYY-MM-DD).")
@click.option("--end-date", "end_date_str", default=None, help="Конец периода (YYYY-MM-DD).")
@click.option("--currencies", default=None, help="Список кодов валют через запятую (например, USD,EUR,GBP,CNY,JPY).")
@click.pass_obj
def analyze_cmd(
    service: MonitoringService,
    source: str | None,
    start_date_str: str | None,
    end_date_str: str | None,
    currencies: str | None,
) -> None:
    """Построить аналитический отчёт: динамика 5+ валют, SMA, выбросы и корреляции."""
    cur_list = [c.strip().upper() for c in currencies.split(",") if c.strip()] if currencies else None
    try:
        report = service.analyze(
            source_code=source,
            start_date=_parse_iso_date(start_date_str),
            end_date=_parse_iso_date(end_date_str),
            currencies=cur_list,
            save_alerts=True,
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc

    click.echo(report.format_text_summary())


@cli.command("plot")
@click.option("--source", default=None, help="Код источника для графиков (frankfurter, cbr_html, cbr_xml).")
@click.option("--output-dir", type=click.Path(file_okay=False, path_type=Path), default=None, help="Каталог для PNG.")
@click.option("--focus", default=None, help="Валюта для детального графика SMA и выбросов (например, USD).")
@click.pass_obj
def plot_cmd(
    service: MonitoringService,
    source: str | None,
    output_dir: Path | None,
    focus: str | None,
) -> None:
    """Построить 3 графика matplotlib (динамика+SMA, корреляции, волатильность)."""
    try:
        paths = service.generate_charts(source_code=source, output_dir=output_dir, focus_currency=focus)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc

    click.echo("Графики успешно сохранены:")
    for path in paths:
        click.echo(f"  - {path}")


@cli.command("export")
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["json", "csv"], case_sensitive=False),
    default="json",
    show_default=True,
    help="Формат экспорта: json (аналитический отчёт) или csv (таблица курсов).",
)
@click.option("--source", default=None, help="Код источника (frankfurter, cbr_html, cbr_xml).")
@click.option("--output", "output_path", type=click.Path(dir_okay=False, path_type=Path), required=True, help="Путь к файлу.")
@click.pass_obj
def export_cmd(service: MonitoringService, fmt: str, source: str | None, output_path: Path) -> None:
    """Экспортировать результаты анализа или курсы валют в JSON / CSV."""
    try:
        saved_path = service.export_report(output_path=output_path, fmt=fmt, source_code=source)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Экспорт завершён: {saved_path}")


@cli.command("notify")
@click.option("--source", default=None, help="Код источника для сводки.")
@click.option("--dry-run", is_flag=True, help="Сформировать сообщение и вывести в консоль без отправки в Telegram.")
@click.pass_obj
def notify_cmd(service: MonitoringService, source: str | None, dry_run: bool) -> None:
    """Отправить аналитическую сводку и алерты о выбросах в Telegram."""
    try:
        result = service.send_telegram_report(source_code=source, dry_run=dry_run)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc

    if dry_run:
        click.echo("--- Превью сообщения Telegram (dry-run) ---")
        click.echo(result.message)
        return

    if result.sent:
        click.echo("Уведомление успешно отправлено в Telegram.")
    else:
        raise click.ClickException(result.error or "Не удалось отправить уведомление в Telegram.")


@cli.command("schedule")
@click.option("--source", default="all", show_default=True, help="Источник данных (all, frankfurter, cbr).")
@click.option("--daily-time", default=None, help="Ежедневное время запуска (HH:MM), например 09:30.")
@click.option("--interval-minutes", type=int, default=None, help="Интервал запуска в минутах (вместо ежедневного).")
@click.option("--days", type=int, default=None, help="Глубина выборки в днях для каждого запуска.")
@click.option("--run-once", is_flag=True, help="Выполнить один плановый цикл и завершить работу.")
@click.option("--dry-run-notify", is_flag=True, help="Не отправлять реальные сообщения в Telegram.")
@click.pass_obj
def schedule_cmd(
    service: MonitoringService,
    source: str,
    daily_time: str | None,
    interval_minutes: int | None,
    days: int | None,
    run_once: bool,
    dry_run_notify: bool,
) -> None:
    """Запустить мониторинг курсов валют по расписанию."""
    lookback = days if days is not None else service.settings.scheduler.lookback_days
    runner = MonitoringScheduler(
        service=service,
        source=source,
        lookback_days=lookback,
        notify=service.settings.scheduler.notify_on_run,
        dry_run_notify=dry_run_notify,
    )
    if run_once:
        stats = runner.run_job()
        click.echo(
            f"Разовый цикл завершён: успешно={stats.sources_succeeded}, "
            f"ошибок={stats.sources_failed}, записей={stats.total_records_saved}"
        )
        return

    click.echo("Планировщик запущен. Для остановки нажмите Ctrl+C.")
    runner.start(daily_time=daily_time, interval_minutes=interval_minutes, run_immediately=True)


if __name__ == "__main__":
    cli()
