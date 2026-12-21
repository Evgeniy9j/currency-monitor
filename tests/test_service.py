"""Тесты сервисного фасада MonitoringService."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from currency_monitor.collectors.http_client import HttpClient
from currency_monitor.config import TelegramConfig
from currency_monitor.models import CurrencyRatePoint
from currency_monitor.notifier import TelegramNotifier
from currency_monitor.service import MonitoringService

SAMPLE_CBR_HTML = """
<table class="data">
  <tr><th>Цифр. код</th><th>Букв. код</th><th>Единиц</th><th>Валюта</th><th>Курс</th></tr>
  <tr><td>840</td><td>USD</td><td>1</td><td>Доллар США</td><td>92,4567</td></tr>
  <tr><td>978</td><td>EUR</td><td>1</td><td>Евро</td><td>100,1234</td></tr>
  <tr><td>392</td><td>JPY</td><td>100</td><td>Японских иен</td><td>61,5000</td></tr>
  <tr><td>156</td><td>CNY</td><td>1</td><td>Китайский юань</td><td>12,8500</td></tr>
  <tr><td>826</td><td>GBP</td><td>1</td><td>Фунт стерлингов</td><td>118,4000</td></tr>
</table>
"""


def _mock_response(status_code: int, text: str) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    resp.encoding = "utf-8"
    return resp


def test_service_fetch_frankfurter_and_cbr_success(test_settings) -> None:
    session = MagicMock(spec=requests.Session)
    session.headers = {}

    ff_payload = json.dumps(
        {
            "amount": 1.0,
            "base": "EUR",
            "date": "2025-10-15",
            "rates": {"USD": 1.09, "GBP": 0.84, "CNY": 7.81, "JPY": 162.1, "CHF": 0.95},
        }
    )

    def _side_effect(url: str, params=None, timeout=None):
        if "frankfurter" in url:
            return _mock_response(200, ff_payload)
        return _mock_response(200, SAMPLE_CBR_HTML)

    session.get.side_effect = _side_effect
    http_client = HttpClient(max_retries=1, session=session, sleep_fn=lambda _: None)
    service = MonitoringService(test_settings, http_client=http_client)

    summaries = service.fetch_data(
        source="all",
        start_date=date(2025, 10, 15),
        end_date=date(2025, 10, 15),
        use_cache=False,
    )
    assert len(summaries) == 2
    assert all(s.status == "success" for s in summaries)
    assert service.repo.count_rates("frankfurter") == 5
    assert service.repo.count_rates("cbr_html") == 5


def test_service_fetch_handles_network_failure_gracefully(test_settings) -> None:
    session = MagicMock(spec=requests.Session)
    session.headers = {}
    session.get.side_effect = requests.exceptions.ConnectionError("offline")
    http_client = HttpClient(max_retries=1, session=session, sleep_fn=lambda _: None)
    service = MonitoringService(test_settings, http_client=http_client)

    summaries = service.fetch_data(
        source="frankfurter",
        start_date=date(2025, 10, 14),
        end_date=date(2025, 10, 15),
        use_cache=False,
    )
    assert len(summaries) == 1
    assert summaries[0].status == "error"
    assert summaries[0].error_message is not None

    logs = service.repo.get_recent_fetch_logs(limit=5)
    assert len(logs) == 1
    assert logs[0]["status"] == "error"


def test_service_unknown_source_raises(test_settings) -> None:
    service = MonitoringService(test_settings)
    with pytest.raises(ValueError, match="Неизвестный"):
        service.fetch_data(source="unknown_source")


def test_service_export_invalid_format_raises(test_settings, tmp_path: Path) -> None:
    service = MonitoringService(test_settings)
    with pytest.raises(ValueError, match="Неподдерживаемый формат"):
        service.export_report(output_path=tmp_path / "out.xml", fmt="xml")


def test_service_send_telegram_marks_alerts_as_sent(
    test_settings,
    sample_rate_points: list[CurrencyRatePoint],
) -> None:
    session = MagicMock(spec=requests.Session)
    ok_resp = MagicMock()
    ok_resp.status_code = 200
    ok_resp.json.return_value = {"ok": True}
    session.post.return_value = ok_resp

    notifier = TelegramNotifier(
        TelegramConfig(enabled=True, bot_token="token", chat_id="12345"),
        session=session,
    )
    service = MonitoringService(test_settings, notifier=notifier)
    service.init_database()
    service.repo.save_rates(sample_rate_points)

    result = service.send_telegram_report(source_code="frankfurter", dry_run=False)
    assert result.sent is True
    assert service.repo.get_alerts(unsent_only=True) == []
    assert len(service.repo.get_alerts(unsent_only=False)) >= 1
