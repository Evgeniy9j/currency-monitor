"""Отправка уведомлений и алертов о выбросах в Telegram."""

from __future__ import annotations

import logging
from dataclasses import dataclass

import requests

from currency_monitor.analytics.analyzer import AnalysisReport
from currency_monitor.config import TelegramConfig

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class NotificationResult:
    """Результат отправки сообщения в Telegram."""

    sent: bool
    dry_run: bool
    message: str
    error: str | None = None


class TelegramNotifier:
    """Клиент Telegram Bot API для отправки сводок и алертов по курсам валют."""

    def __init__(
        self,
        config: TelegramConfig,
        timeout_seconds: float = 10.0,
        session: requests.Session | None = None,
    ) -> None:
        self.config = config
        self.timeout_seconds = timeout_seconds
        self.session = session or requests.Session()

    def is_configured(self) -> bool:
        return bool(self.config.bot_token.strip() and self.config.chat_id.strip())

    def format_report_message(self, report: AnalysisReport) -> str:
        """Сформировать компактное сообщение для Telegram по результатам анализа."""
        header = (
            f"*Мониторинг курсов валют* (`{report.source_code}`)\n"
            f"Период: `{report.start_date.isoformat()}` — `{report.end_date.isoformat()}`\n"
            f"Базовая валюта: *{report.base_currency}*\n"
        )

        rate_lines = ["\n*Динамика курсов:*"]
        for s in report.stats:
            arrow = "📈" if s.change_pct > 0 else ("📉" if s.change_pct < 0 else "➖")
            rate_lines.append(
                f"{arrow} `{s.currency_code}`: *{s.end_rate:.4f}* ({s.change_pct:+.2f}%) | "
                f"SMA{report.sma_short_window}: `{s.latest_sma_short:.4f}`"
            )

        corr_lines: list[str] = []
        if report.top_correlations:
            corr_lines.append("\n*Топ корреляций:*")
            for pair in report.top_correlations[:3]:
                corr_lines.append(f"• `{pair.currency_a}` ↔ `{pair.currency_b}`: `{pair.correlation:+.3f}`")

        outlier_lines: list[str] = []
        if report.outliers:
            outlier_lines.append(f"\n⚠️ *Обнаружены выбросы ({len(report.outliers)}):*")
            for o in report.outliers[:5]:
                outlier_lines.append(
                    f"• `{o.rate_date.isoformat()}` `{o.currency_code}`: "
                    f"`{o.rate:.4f}` ({o.daily_return_pct:+.2f}%, z={o.z_score:+.2f})"
                )
        else:
            outlier_lines.append("\n✅ Аномальных выбросов за период не обнаружено.")

        return "\n".join([header, *rate_lines, *corr_lines, *outlier_lines])

    def send_message(self, text: str, dry_run: bool = False) -> NotificationResult:
        """Отправить текстовое сообщение в Telegram Bot API."""
        if dry_run:
            logger.info("Telegram dry-run: сообщение сформировано (%d симв.), отправка пропущена.", len(text))
            return NotificationResult(sent=False, dry_run=True, message=text)

        if not self.is_configured():
            msg = "Telegram не настроен: укажите TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID в .env или config.yaml"
            logger.warning(msg)
            return NotificationResult(sent=False, dry_run=False, message=text, error=msg)

        url = f"{self.config.api_base_url}/bot{self.config.bot_token}/sendMessage"
        payload = {
            "chat_id": self.config.chat_id,
            "text": text,
            "parse_mode": "Markdown",
            "disable_web_page_preview": True,
        }

        try:
            response = self.session.post(url, json=payload, timeout=self.timeout_seconds)
            if response.status_code >= 400:
                err = f"Ошибка Telegram API (HTTP {response.status_code}): {response.text[:200]}"
                logger.error(err)
                return NotificationResult(sent=False, dry_run=False, message=text, error=err)

            data = response.json()
            if not data.get("ok", False):
                err = f"Telegram API вернул ok=false: {data}"
                logger.error(err)
                return NotificationResult(sent=False, dry_run=False, message=text, error=err)

            logger.info("Уведомление успешно отправлено в Telegram (chat_id=%s).", self.config.chat_id)
            return NotificationResult(sent=True, dry_run=False, message=text)

        except (requests.exceptions.RequestException, ValueError) as exc:
            err = f"Сбой при отправке сообщения в Telegram: {exc}"
            logger.error(err)
            return NotificationResult(sent=False, dry_run=False, message=text, error=err)
