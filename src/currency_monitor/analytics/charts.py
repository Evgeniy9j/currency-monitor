"""Построение трёх аналитических графиков курсов валют в matplotlib."""

from __future__ import annotations

import logging
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np

from currency_monitor.analytics.analyzer import AnalysisReport

logger = logging.getLogger(__name__)


class ChartGenerator:
    """Генератор трёх графиков matplotlib для анализа курсов валют."""

    def __init__(self, dpi: int = 150) -> None:
        self.dpi = dpi

    def generate_all(
        self,
        report: AnalysisReport,
        output_dir: Path | str,
        focus_currency: str | None = None,
    ) -> list[Path]:
        """Построить все 3 графика и вернуть список путей к PNG-файлам."""
        out_path = Path(output_dir)
        out_path.mkdir(parents=True, exist_ok=True)

        prefix = report.source_code
        p1 = self.plot_dynamics_and_sma(
            report=report,
            output_path=out_path / f"{prefix}_01_dynamics_sma_outliers.png",
            focus_currency=focus_currency,
        )
        p2 = self.plot_correlation_heatmap(
            report=report,
            output_path=out_path / f"{prefix}_02_correlation_heatmap.png",
        )
        p3 = self.plot_volatility_and_returns(
            report=report,
            output_path=out_path / f"{prefix}_03_volatility_and_returns.png",
        )
        logger.info("Построено 3 графика в каталоге %s", out_path)
        return [p1, p2, p3]

    def plot_dynamics_and_sma(
        self,
        report: AnalysisReport,
        output_path: Path | str,
        focus_currency: str | None = None,
    ) -> Path:
        """График 1: Нормализованная динамика 5+ валют + курс выбранной валюты с SMA и выбросами."""
        target_path = Path(output_path)
        target_path.parent.mkdir(parents=True, exist_ok=True)

        pivot = report.pivot_rates
        normalized = pivot.divide(pivot.iloc[0]) * 100.0

        chosen = focus_currency.upper() if focus_currency and focus_currency.upper() in pivot.columns else (
            "USD" if "USD" in pivot.columns else str(pivot.columns[0])
        )

        fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(12, 9), sharex=True, gridspec_kw={"height_ratios": [1.1, 1.0]})

        # Верхний график: сравнение динамики всех валют (индекс, база = 100)
        for col in normalized.columns:
            ax1.plot(normalized.index, normalized[col], linewidth=1.8, label=str(col))
        ax1.axhline(100.0, color="#666666", linestyle="--", linewidth=0.9, alpha=0.7)
        ax1.set_title(
            f"Нормализованная динамика курсов валют ({report.source_code}, база=100 на {report.start_date})",
            fontsize=12,
            fontweight="bold",
        )
        ax1.set_ylabel("Индекс (начало = 100)")
        ax1.grid(True, linestyle=":", alpha=0.6)
        ax1.legend(loc="upper left", ncol=min(4, len(normalized.columns)), frameon=True, fontsize=9)

        # Нижний график: детальная кривая выбранной валюты + SMA + выбросы
        ax2.plot(pivot.index, pivot[chosen], color="#1f77b4", linewidth=1.8, label=f"{chosen} ({report.base_currency})")
        ax2.plot(
            report.sma_short.index,
            report.sma_short[chosen],
            color="#ff7f0e",
            linewidth=1.5,
            linestyle="--",
            label=f"SMA({report.sma_short_window})",
        )
        ax2.plot(
            report.sma_long.index,
            report.sma_long[chosen],
            color="#2ca02c",
            linewidth=1.5,
            linestyle="-.",
            label=f"SMA({report.sma_long_window})",
        )

        chosen_outliers = [o for o in report.outliers if o.currency_code == chosen]
        if chosen_outliers:
            o_dates = [o.rate_date for o in chosen_outliers]
            o_rates = [o.rate for o in chosen_outliers]
            ax2.scatter(o_dates, o_rates, color="#d62728", s=65, zorder=5, label=f"Выбросы ({len(chosen_outliers)})")

        ax2.set_title(
            f"Курс {chosen}/{report.base_currency}, скользящие средние и выбросы",
            fontsize=11,
            fontweight="bold",
        )
        ax2.set_ylabel(f"Курс ({report.base_currency})")
        ax2.set_xlabel("Дата")
        ax2.grid(True, linestyle=":", alpha=0.6)
        ax2.legend(loc="best", frameon=True, fontsize=9)

        ax2.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m-%d"))
        fig.autofmt_xdate(rotation=30)
        fig.tight_layout()
        fig.savefig(target_path, dpi=self.dpi)
        plt.close(fig)
        return target_path

    def plot_correlation_heatmap(
        self,
        report: AnalysisReport,
        output_path: Path | str,
    ) -> Path:
        """График 2: Тепловая карта корреляционной матрицы Пирсона между валютами."""
        target_path = Path(output_path)
        target_path.parent.mkdir(parents=True, exist_ok=True)

        corr = report.correlation_matrix.fillna(0.0)
        labels = [str(c) for c in corr.columns]
        matrix = corr.to_numpy(dtype=float)

        fig, ax = plt.subplots(figsize=(8.5, 7))
        im = ax.imshow(matrix, cmap="coolwarm", vmin=-1.0, vmax=1.0, aspect="auto")

        ax.set_xticks(np.arange(len(labels)))
        ax.set_yticks(np.arange(len(labels)))
        ax.set_xticklabels(labels, fontsize=10, fontweight="bold")
        ax.set_yticklabels(labels, fontsize=10, fontweight="bold")

        for i in range(len(labels)):
            for j in range(len(labels)):
                val = matrix[i, j]
                text_color = "white" if abs(val) > 0.6 else "black"
                ax.text(j, i, f"{val:.2f}", ha="center", va="center", color=text_color, fontsize=9.5, fontweight="bold")

        cbar = fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04)
        cbar.set_label("Коэффициент корреляции Пирсона (r)")

        ax.set_title(
            f"Корреляция дневных изменений курсов валют ({report.source_code})\n"
            f"Период: {report.start_date} — {report.end_date}",
            fontsize=11.5,
            fontweight="bold",
            pad=12,
        )
        fig.tight_layout()
        fig.savefig(target_path, dpi=self.dpi)
        plt.close(fig)
        return target_path

    def plot_volatility_and_returns(
        self,
        report: AnalysisReport,
        output_path: Path | str,
    ) -> Path:
        """График 3: Распределение дневных изменений (%) и сравнительная волатильность валют."""
        target_path = Path(output_path)
        target_path.parent.mkdir(parents=True, exist_ok=True)

        returns = report.daily_returns.dropna(how="all")
        currencies = [s.currency_code for s in report.stats]

        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13, 5.5))

        # Левый график: Boxplot дневных изменений (%)
        box_data = [
            returns[code].dropna().to_numpy(dtype=float) if code in returns.columns and not returns[code].dropna().empty else np.array([0.0])
            for code in currencies
        ]
        bp = ax1.boxplot(
            box_data,
            tick_labels=currencies,
            patch_artist=True,
            flierprops={"marker": "o", "markerfacecolor": "#d62728", "markersize": 5, "alpha": 0.75},
        )
        colors = plt.cm.Set2(np.linspace(0, 1, max(1, len(currencies))))
        for patch, color in zip(bp["boxes"], colors):
            patch.set_facecolor(color)
            patch.set_alpha(0.75)

        ax1.axhline(0.0, color="#555555", linestyle="--", linewidth=0.9)
        ax1.set_title("Распределение дневных изменений (%)", fontsize=11, fontweight="bold")
        ax1.set_ylabel("Дневное изменение, %")
        ax1.set_xlabel("Валюта")
        ax1.grid(True, axis="y", linestyle=":", alpha=0.6)

        # Правый график: Волатильность (стандартное отклонение дневных доходностей) и число выбросов
        sorted_stats = sorted(report.stats, key=lambda s: s.daily_volatility_pct)
        y_labels = [s.currency_code for s in sorted_stats]
        vol_values = [s.daily_volatility_pct for s in sorted_stats]
        bars = ax2.barh(y_labels, vol_values, color="#4c78a8", alpha=0.88)

        max_vol = max(vol_values) if vol_values else 1.0
        for bar, stat in zip(bars, sorted_stats):
            ax2.text(
                bar.get_width() + max_vol * 0.02 + 0.01,
                bar.get_y() + bar.get_height() / 2.0,
                f"{stat.daily_volatility_pct:.2f}% (выбр.: {stat.outliers_count})",
                va="center",
                fontsize=8.5,
            )

        ax2.set_xlim(0, max(max_vol * 1.45, 0.2))
        ax2.set_title("Дневная волатильность и число выбросов", fontsize=11, fontweight="bold")
        ax2.set_xlabel("Стандартное отклонение дневного изменения, %")
        ax2.grid(True, axis="x", linestyle=":", alpha=0.6)

        fig.suptitle(
            f"Волатильность и аномалии курсов валют ({report.source_code}, {report.start_date} — {report.end_date})",
            fontsize=12,
            fontweight="bold",
        )
        fig.tight_layout()
        fig.savefig(target_path, dpi=self.dpi)
        plt.close(fig)
        return target_path
