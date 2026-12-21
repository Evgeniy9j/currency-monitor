"""Тесты pandas-аналитики (динамика 5+ валют, SMA, выбросы, корреляции) и 3 графиков matplotlib."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from currency_monitor.analytics.analyzer import CurrencyAnalyzer
from currency_monitor.analytics.charts import ChartGenerator
from currency_monitor.models import CurrencyRatePoint
from currency_monitor.storage.repository import RateRepository


def test_analyzer_computes_dynamics_sma_outliers_and_correlations(
    initialized_repo: RateRepository,
    sample_rate_points: list[CurrencyRatePoint],
) -> None:
    initialized_repo.save_rates(sample_rate_points)
    df = initialized_repo.load_rates_dataframe(source_code="frankfurter")

    analyzer = CurrencyAnalyzer(sma_short_window=5, sma_long_window=10, outlier_z_threshold=2.0)
    report = analyzer.analyze(df, source_code="frankfurter")

    # Проверяем охват 5+ валют
    assert len(report.stats) == 6
    assert report.source_code == "frankfurter"
    assert report.base_currency == "EUR"

    # Проверяем, что выброс USD на 2025-10-13 (день index=12) обнаружен
    usd_outliers = [o for o in report.outliers if o.currency_code == "USD"]
    assert any(o.rate_date == date(2025, 10, 13) for o in usd_outliers)

    # Проверяем корреляционную матрицу и отрицательную корреляцию с JPY
    assert report.correlation_matrix.shape == (6, 6)
    assert len(report.top_correlations) > 0
    assert float(report.correlation_matrix.loc["GBP", "CNY"]) > 0.8
    assert float(report.correlation_matrix.loc["GBP", "JPY"]) < -0.8

    # Проверяем сериализацию и текстовую сводку
    as_dict = report.to_dict()
    assert as_dict["currencies_count"] == 6
    assert "correlation_matrix" in as_dict
    summary = report.format_text_summary()
    assert "Аналитический отчёт" in summary
    assert "USD" in summary


def test_analyzer_raises_on_empty_dataframe() -> None:
    analyzer = CurrencyAnalyzer()
    with pytest.raises(ValueError, match="пуст"):
        analyzer.analyze(pd.DataFrame())


def test_chart_generator_creates_three_valid_png_files(
    initialized_repo: RateRepository,
    sample_rate_points: list[CurrencyRatePoint],
    tmp_path: Path,
) -> None:
    initialized_repo.save_rates(sample_rate_points)
    df = initialized_repo.load_rates_dataframe(source_code="frankfurter")
    report = CurrencyAnalyzer(sma_short_window=5, sma_long_window=10).analyze(df)

    generator = ChartGenerator(dpi=100)
    chart_paths = generator.generate_all(report=report, output_dir=tmp_path / "charts", focus_currency="USD")

    assert len(chart_paths) == 3
    for path in chart_paths:
        assert path.exists()
        raw = path.read_bytes()
        assert len(raw) > 5_000
        # Проверяем PNG-сигнатуру файла
        assert raw[:8] == b"\x89PNG\r\n\x1a\n"
