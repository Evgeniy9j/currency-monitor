"""Аналитика курсов валют на базе pandas и визуализация в matplotlib."""

from __future__ import annotations

from currency_monitor.analytics.analyzer import (
    AnalysisReport,
    CorrelationPair,
    CurrencyAnalyzer,
    CurrencyStats,
    OutlierPoint,
)
from currency_monitor.analytics.charts import ChartGenerator

__all__ = [
    "AnalysisReport",
    "ChartGenerator",
    "CorrelationPair",
    "CurrencyAnalyzer",
    "CurrencyStats",
    "OutlierPoint",
]
