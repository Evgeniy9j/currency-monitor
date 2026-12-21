"""Анализ временных рядов курсов валют с помощью pandas."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from typing import Any

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class CurrencyStats:
    """Сводная статистика динамики по одной валюте."""

    currency_code: str
    base_currency: str
    observations: int
    start_date: date
    end_date: date
    start_rate: float
    end_rate: float
    min_rate: float
    max_rate: float
    mean_rate: float
    std_rate: float
    change_abs: float
    change_pct: float
    daily_volatility_pct: float
    latest_sma_short: float
    latest_sma_long: float
    outliers_count: int


@dataclass(frozen=True)
class OutlierPoint:
    """Выброс (аномальное изменение) курса валюты."""

    currency_code: str
    rate_date: date
    rate: float
    daily_return_pct: float
    z_score: float
    method: str = "z-score"


@dataclass(frozen=True)
class CorrelationPair:
    """Пара валют с коэффициентом корреляции Пирсона."""

    currency_a: str
    currency_b: str
    correlation: float


@dataclass
class AnalysisReport:
    """Полный результат аналитики курсов валют."""

    source_code: str
    base_currency: str
    start_date: date
    end_date: date
    sma_short_window: int
    sma_long_window: int
    outlier_z_threshold: float
    stats: list[CurrencyStats]
    outliers: list[OutlierPoint]
    correlation_matrix: pd.DataFrame
    level_correlation_matrix: pd.DataFrame
    top_correlations: list[CorrelationPair]
    pivot_rates: pd.DataFrame
    daily_returns: pd.DataFrame
    sma_short: pd.DataFrame
    sma_long: pd.DataFrame

    def to_dict(self) -> dict[str, Any]:
        """Сериализовать отчёт в словарь, пригодный для JSON-экспорта."""
        stats_serialized = []
        for s in self.stats:
            row = asdict(s)
            row["start_date"] = s.start_date.isoformat()
            row["end_date"] = s.end_date.isoformat()
            stats_serialized.append(row)

        outliers_serialized = []
        for o in self.outliers:
            row = asdict(o)
            row["rate_date"] = o.rate_date.isoformat()
            outliers_serialized.append(row)

        return {
            "source_code": self.source_code,
            "base_currency": self.base_currency,
            "period": {
                "start_date": self.start_date.isoformat(),
                "end_date": self.end_date.isoformat(),
            },
            "parameters": {
                "sma_short_window": self.sma_short_window,
                "sma_long_window": self.sma_long_window,
                "outlier_z_threshold": self.outlier_z_threshold,
            },
            "currencies_count": len(self.stats),
            "stats": stats_serialized,
            "outliers": outliers_serialized,
            "top_correlations": [asdict(pair) for pair in self.top_correlations],
            "correlation_matrix": self.correlation_matrix.round(4).where(pd.notna(self.correlation_matrix), None).to_dict(),
            "level_correlation_matrix": self.level_correlation_matrix.round(4).where(
                pd.notna(self.level_correlation_matrix), None
            ).to_dict(),
        }

    def format_text_summary(self) -> str:
        """Сформировать читаемую текстовую сводку отчёта."""
        lines = [
            f"Аналитический отчёт по курсам валют ({self.source_code}, база: {self.base_currency})",
            f"Период: {self.start_date.isoformat()} — {self.end_date.isoformat()}",
            f"Валют в анализе: {len(self.stats)} | Обнаружено выбросов: {len(self.outliers)}",
            "",
            "Динамика валют:",
        ]
        for s in self.stats:
            sign = "+" if s.change_pct >= 0 else ""
            lines.append(
                f"  • {s.currency_code}: {s.end_rate:.4f} {s.base_currency} "
                f"({sign}{s.change_pct:.2f}%), "
                f"SMA{self.sma_short_window}={s.latest_sma_short:.4f}, "
                f"волат.={s.daily_volatility_pct:.2f}%, выбросы={s.outliers_count}"
            )

        if self.top_correlations:
            lines.append("")
            lines.append("Наиболее сильные корреляции (Пирсон):")
            for pair in self.top_correlations[:5]:
                lines.append(f"  • {pair.currency_a} ↔ {pair.currency_b}: r = {pair.correlation:+.3f}")

        if self.outliers:
            lines.append("")
            lines.append("Последние аномалии / выбросы:")
            for o in self.outliers[:5]:
                lines.append(
                    f"  • {o.rate_date.isoformat()} | {o.currency_code}: "
                    f"курс={o.rate:.4f}, изм.={o.daily_return_pct:+.2f}%, z={o.z_score:+.2f}"
                )

        return "\n".join(lines)


class CurrencyAnalyzer:
    """Вычисление динамики, скользящих средних, выбросов и корреляций в pandas."""

    def __init__(
        self,
        sma_short_window: int = 7,
        sma_long_window: int = 14,
        outlier_z_threshold: float = 2.0,
    ) -> None:
        self.sma_short_window = max(2, int(sma_short_window))
        self.sma_long_window = max(self.sma_short_window, int(sma_long_window))
        self.outlier_z_threshold = float(outlier_z_threshold)

    def analyze(self, df: pd.DataFrame, source_code: str | None = None) -> AnalysisReport:
        """Выполнить полный анализ по таблице курсов валют."""
        if df.empty:
            raise ValueError("Нет данных для анализа: DataFrame пуст")

        working = df.copy()
        if source_code:
            working = working[working["source_code"] == source_code]
            if working.empty:
                raise ValueError(f"Нет данных для источника {source_code!r}")
            resolved_source = source_code
        else:
            resolved_source = str(working["source_code"].iloc[0])
            working = working[working["source_code"] == resolved_source]

        base_currency = str(working["base_currency"].iloc[0])
        working["rate_date"] = pd.to_datetime(working["rate_date"])
        working = working.sort_values(["rate_date", "currency_code"])

        pivot = (
            working.pivot_table(
                index="rate_date",
                columns="currency_code",
                values="rate",
                aggfunc="last",
            )
            .sort_index()
        )
        pivot = pivot.dropna(axis=1, how="all")
        if pivot.empty:
            raise ValueError("После группировки данных по датам и валютам таблица оказалась пустой")

        # Заполняем единичные пропуски предыдущим известным значением для корректного расчёта SMA
        pivot_filled = pivot.ffill().bfill()
        daily_returns = pivot_filled.pct_change() * 100.0
        sma_short = pivot_filled.rolling(window=self.sma_short_window, min_periods=1).mean()
        sma_long = pivot_filled.rolling(window=self.sma_long_window, min_periods=1).mean()

        outliers = self._detect_outliers(pivot_filled, daily_returns)
        outliers_by_currency: dict[str, int] = {}
        for o in outliers:
            outliers_by_currency[o.currency_code] = outliers_by_currency.get(o.currency_code, 0) + 1

        stats: list[CurrencyStats] = []
        for col in pivot_filled.columns:
            series = pivot[col].dropna()
            filled_series = pivot_filled[col]
            ret_series = daily_returns[col].dropna()

            start_val = float(series.iloc[0])
            end_val = float(series.iloc[-1])
            change_abs = end_val - start_val
            change_pct = (change_abs / start_val * 100.0) if start_val != 0 else 0.0
            volatility = float(ret_series.std(ddof=1)) if len(ret_series) > 1 else 0.0
            if np.isnan(volatility):
                volatility = 0.0

            std_rate = float(filled_series.std(ddof=1)) if len(filled_series) > 1 else 0.0
            if np.isnan(std_rate):
                std_rate = 0.0

            stats.append(
                CurrencyStats(
                    currency_code=str(col),
                    base_currency=base_currency,
                    observations=int(len(series)),
                    start_date=series.index[0].date(),
                    end_date=series.index[-1].date(),
                    start_rate=round(start_val, 6),
                    end_rate=round(end_val, 6),
                    min_rate=round(float(series.min()), 6),
                    max_rate=round(float(series.max()), 6),
                    mean_rate=round(float(series.mean()), 6),
                    std_rate=round(std_rate, 6),
                    change_abs=round(change_abs, 6),
                    change_pct=round(change_pct, 4),
                    daily_volatility_pct=round(volatility, 4),
                    latest_sma_short=round(float(sma_short[col].iloc[-1]), 6),
                    latest_sma_long=round(float(sma_long[col].iloc[-1]), 6),
                    outliers_count=outliers_by_currency.get(str(col), 0),
                )
            )

        returns_clean = daily_returns.dropna(how="all")
        if len(returns_clean) >= 2:
            corr_matrix = returns_clean.corr(method="pearson")
        else:
            corr_matrix = pivot_filled.corr(method="pearson")

        level_corr_matrix = pivot_filled.corr(method="pearson")
        top_correlations = self._extract_top_correlations(corr_matrix)

        return AnalysisReport(
            source_code=resolved_source,
            base_currency=base_currency,
            start_date=pivot_filled.index[0].date(),
            end_date=pivot_filled.index[-1].date(),
            sma_short_window=self.sma_short_window,
            sma_long_window=self.sma_long_window,
            outlier_z_threshold=self.outlier_z_threshold,
            stats=stats,
            outliers=outliers,
            correlation_matrix=corr_matrix,
            level_correlation_matrix=level_corr_matrix,
            top_correlations=top_correlations,
            pivot_rates=pivot_filled,
            daily_returns=daily_returns,
            sma_short=sma_short,
            sma_long=sma_long,
        )

    def _detect_outliers(
        self,
        pivot_rates: pd.DataFrame,
        daily_returns: pd.DataFrame,
    ) -> list[OutlierPoint]:
        """Поиск выбросов по Z-score дневных доходностей (с проверкой IQR для коротких рядов)."""
        found: list[OutlierPoint] = []
        seen: set[tuple[str, date]] = set()

        for col in pivot_rates.columns:
            ret = daily_returns[col].dropna()
            if len(ret) >= 3:
                mean_r = float(ret.mean())
                std_r = float(ret.std(ddof=1))
                if std_r > 1e-12:
                    z_scores = (ret - mean_r) / std_r
                    for ts, z_val in z_scores.items():
                        if abs(float(z_val)) >= self.outlier_z_threshold:
                            day = ts.date()
                            key = (str(col), day)
                            if key not in seen:
                                seen.add(key)
                                found.append(
                                    OutlierPoint(
                                        currency_code=str(col),
                                        rate_date=day,
                                        rate=round(float(pivot_rates.loc[ts, col]), 6),
                                        daily_return_pct=round(float(ret.loc[ts]), 4),
                                        z_score=round(float(z_val), 3),
                                        method="z-score",
                                    )
                                )

            # Дополнительно ищем явные выбросы уровня курса методом межквартильного размаха (IQR)
            series = pivot_rates[col].dropna()
            if len(series) >= 5:
                q1 = float(series.quantile(0.25))
                q3 = float(series.quantile(0.75))
                iqr = q3 - q1
                if iqr > 1e-12:
                    lower = q1 - 1.5 * iqr
                    upper = q3 + 1.5 * iqr
                    s_mean = float(series.mean())
                    s_std = float(series.std(ddof=1)) or 1.0
                    for ts, val in series.items():
                        fval = float(val)
                        if fval < lower or fval > upper:
                            day = ts.date()
                            key = (str(col), day)
                            if key not in seen:
                                seen.add(key)
                                ret_val = float(daily_returns.loc[ts, col]) if pd.notna(daily_returns.loc[ts, col]) else 0.0
                                found.append(
                                    OutlierPoint(
                                        currency_code=str(col),
                                        rate_date=day,
                                        rate=round(fval, 6),
                                        daily_return_pct=round(ret_val, 4),
                                        z_score=round((fval - s_mean) / s_std, 3),
                                        method="iqr",
                                    )
                                )

        found.sort(key=lambda item: (item.rate_date, abs(item.z_score)), reverse=True)
        return found

    @staticmethod
    def _extract_top_correlations(corr_matrix: pd.DataFrame) -> list[CorrelationPair]:
        pairs: list[CorrelationPair] = []
        cols = list(corr_matrix.columns)
        for i in range(len(cols)):
            for j in range(i + 1, len(cols)):
                val = corr_matrix.iloc[i, j]
                if pd.notna(val):
                    pairs.append(
                        CorrelationPair(
                            currency_a=str(cols[i]),
                            currency_b=str(cols[j]),
                            correlation=round(float(val), 4),
                        )
                    )
        pairs.sort(key=lambda p: abs(p.correlation), reverse=True)
        return pairs
