"""Интеграционные тесты CLI команд на базе Click."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner

from currency_monitor.cli import cli
from currency_monitor.models import CurrencyRatePoint
from currency_monitor.service import FetchSummary
from currency_monitor.storage.database import Database
from currency_monitor.storage.migrations import MigrationRunner
from currency_monitor.storage.repository import RateRepository


def _create_cli_config(tmp_path: Path, migrations_dir: Path) -> Path:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        f"""
app:
  name: "CLI Test"
  log_level: "INFO"
  log_file: "{(tmp_path / 'logs' / 'cli.log').as_posix()}"
database:
  path: "{(tmp_path / 'data' / 'cli.db').as_posix()}"
  migrations_dir: "{migrations_dir.as_posix()}"
cache:
  enabled: true
  directory: "{(tmp_path / 'cache').as_posix()}"
  ttl_seconds: 3600
analytics:
  sma_short_window: 5
  sma_long_window: 10
  outlier_z_threshold: 2.0
  output_dir: "{(tmp_path / 'output').as_posix()}"
""",
        encoding="utf-8",
    )
    return cfg


def test_cli_full_workflow(tmp_path: Path, sample_rate_points: list[CurrencyRatePoint]) -> None:
    migrations_dir = Path(__file__).resolve().parent.parent / "migrations"
    cfg_path = _create_cli_config(tmp_path, migrations_dir)
    runner = CliRunner()

    # 1. init-db
    res_init = runner.invoke(cli, ["--config", str(cfg_path), "init-db"])
    assert res_init.exit_code == 0, res_init.output
    assert "Применены миграции" in res_init.output

    # 2. add-currency
    res_add = runner.invoke(
        cli,
        ["--config", str(cfg_path), "add-currency", "TRY", "--name", "Турецкая лира", "--symbol", "₺"],
    )
    assert res_add.exit_code == 0, res_add.output
    assert "TRY" in res_add.output

    # 3. list-currencies
    res_list = runner.invoke(cli, ["--config", str(cfg_path), "list-currencies"])
    assert res_list.exit_code == 0, res_list.output
    assert "TRY" in res_list.output
    assert "frankfurter" in res_list.output

    # Предзаполняем БД тестовыми курсами для команд анализа, графиков, экспорта и уведомлений
    db = Database(tmp_path / "data" / "cli.db")
    MigrationRunner(db, migrations_dir).apply_pending()
    RateRepository(db).save_rates(sample_rate_points)

    # 4. fetch (с моком сетевого вызова)
    with patch(
        "currency_monitor.service.MonitoringService.fetch_data",
        return_value=[FetchSummary("frankfurter", "success", 120, False)],
    ):
        res_fetch = runner.invoke(cli, ["--config", str(cfg_path), "fetch", "--source", "frankfurter", "--days", "14"])
        assert res_fetch.exit_code == 0, res_fetch.output
        assert "[OK] frankfurter" in res_fetch.output

    # 5. analyze
    res_analyze = runner.invoke(cli, ["--config", str(cfg_path), "analyze", "--source", "frankfurter"])
    assert res_analyze.exit_code == 0, res_analyze.output
    assert "Аналитический отчёт" in res_analyze.output
    assert "USD" in res_analyze.output

    # 6. plot
    charts_dir = tmp_path / "charts_out"
    res_plot = runner.invoke(
        cli,
        ["--config", str(cfg_path), "plot", "--source", "frankfurter", "--output-dir", str(charts_dir)],
    )
    assert res_plot.exit_code == 0, res_plot.output
    assert len(list(charts_dir.glob("*.png"))) == 3

    # 7. export (JSON и CSV)
    json_out = tmp_path / "report.json"
    res_json = runner.invoke(
        cli,
        ["--config", str(cfg_path), "export", "--format", "json", "--source", "frankfurter", "--output", str(json_out)],
    )
    assert res_json.exit_code == 0, res_json.output
    parsed_json = json.loads(json_out.read_text(encoding="utf-8"))
    assert parsed_json["currencies_count"] == 6

    csv_out = tmp_path / "rates.csv"
    res_csv = runner.invoke(
        cli,
        ["--config", str(cfg_path), "export", "--format", "csv", "--source", "frankfurter", "--output", str(csv_out)],
    )
    assert res_csv.exit_code == 0, res_csv.output
    assert csv_out.exists() and len(csv_out.read_text(encoding="utf-8").splitlines()) > 100

    # 8. notify --dry-run
    res_notify = runner.invoke(cli, ["--config", str(cfg_path), "notify", "--source", "frankfurter", "--dry-run"])
    assert res_notify.exit_code == 0, res_notify.output
    assert "Превью сообщения Telegram" in res_notify.output

    # 9. schedule --run-once
    with patch(
        "currency_monitor.service.MonitoringService.fetch_data",
        return_value=[FetchSummary("frankfurter", "success", 120, True)],
    ):
        res_sched = runner.invoke(
            cli,
            [
                "--config",
                str(cfg_path),
                "schedule",
                "--source",
                "frankfurter",
                "--run-once",
                "--dry-run-notify",
            ],
        )
        assert res_sched.exit_code == 0, res_sched.output
        assert "Разовый цикл завершён" in res_sched.output
