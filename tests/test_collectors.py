"""Тесты кэша, HTTP-клиента (retry/таймауты/ошибки) и парсеров Frankfurter и ЦБ РФ."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from currency_monitor.collectors.cache import FileCache
from currency_monitor.collectors.cbr import CbrCollector
from currency_monitor.collectors.exceptions import (
    NetworkError,
    ParseError,
    RequestTimeoutError,
    UnexpectedFormatError,
)
from currency_monitor.collectors.frankfurter import FrankfurterCollector
from currency_monitor.collectors.http_client import HttpClient

SAMPLE_CBR_HTML = """
<!doctype html>
<html>
<body>
<table class="data">
  <tr>
    <th>Цифр. код</th><th>Букв. код</th><th>Единиц</th><th>Валюта</th><th>Курс</th>
  </tr>
  <tr><td>840</td><td>USD</td><td>1</td><td>Доллар США</td><td>92,4567</td></tr>
  <tr><td>978</td><td>EUR</td><td>1</td><td>Евро</td><td>100,1234</td></tr>
  <tr><td>392</td><td>JPY</td><td>100</td><td>Японских иен</td><td>61,5000</td></tr>
  <tr><td>156</td><td>CNY</td><td>1</td><td>Китайский юань</td><td>12,8500</td></tr>
  <tr><td>826</td><td>GBP</td><td>1</td><td>Фунт стерлингов</td><td>118,4000</td></tr>
</table>
</body>
</html>
"""

SAMPLE_CBR_XML = """<?xml version="1.0" encoding="windows-1251"?>
<ValCurs Date="15.10.2025" name="Foreign Currency Market">
  <Valute ID="R01235">
    <NumCode>840</NumCode>
    <CharCode>USD</CharCode>
    <Nominal>1</Nominal>
    <Name>Доллар США</Name>
    <Value>92,4567</Value>
  </Valute>
  <Valute ID="R01820">
    <NumCode>392</NumCode>
    <CharCode>JPY</CharCode>
    <Nominal>100</Nominal>
    <Name>Японских иен</Name>
    <Value>61,5000</Value>
  </Valute>
</ValCurs>
"""


def _make_response(status_code: int = 200, text: str = "{}") -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    resp.encoding = "utf-8"
    return resp


def test_file_cache_set_get_expire_and_corrupt(tmp_path: Path) -> None:
    cache = FileCache(directory=tmp_path / "cache", ttl_seconds=60, enabled=True)
    assert cache.get("missing") is None

    cache.set("k1", "payload-1")
    assert cache.get("k1") == "payload-1"

    # Повреждённый JSON удаляется и возвращает None
    cache_files = list((tmp_path / "cache").glob("*.json"))
    assert len(cache_files) == 1
    cache_files[0].write_text("{corrupt", encoding="utf-8")
    assert cache.get("k1") is None

    # Очистка кэша
    cache.set("k2", "payload-2")
    assert cache.clear() == 1
    assert cache.get("k2") is None


def test_http_client_retries_on_timeout_and_503_then_succeeds(tmp_path: Path) -> None:
    session = MagicMock(spec=requests.Session)
    session.headers = {}
    session.get.side_effect = [
        requests.exceptions.Timeout("read timed out"),
        _make_response(status_code=503, text="Service Unavailable"),
        _make_response(status_code=200, text='{"ok": true}'),
    ]
    sleeps: list[float] = []
    cache = FileCache(directory=tmp_path / "cache", ttl_seconds=3600)
    client = HttpClient(
        timeout_seconds=3.0,
        max_retries=3,
        backoff_factor=0.5,
        cache=cache,
        session=session,
        sleep_fn=sleeps.append,
    )

    resp = client.get_text("https://example.test/data")
    assert resp.text == '{"ok": true}'
    assert resp.from_cache is False
    assert len(sleeps) == 2
    assert sleeps == [0.5, 1.0]

    # Второй вызов берётся из кэша без обращения к session.get
    cached_resp = client.get_text("https://example.test/data")
    assert cached_resp.from_cache is True
    assert session.get.call_count == 3


def test_http_client_raises_timeout_and_network_errors() -> None:
    session = MagicMock(spec=requests.Session)
    session.headers = {}
    session.get.side_effect = requests.exceptions.Timeout("timeout")
    client = HttpClient(max_retries=2, backoff_factor=0.01, session=session, sleep_fn=lambda _: None)

    with pytest.raises(RequestTimeoutError):
        client.get_text("https://example.test/slow", use_cache=False)

    session.get.side_effect = None
    session.get.return_value = _make_response(status_code=404, text="Not Found")
    with pytest.raises(NetworkError, match="404"):
        client.get_text("https://example.test/missing", use_cache=False)


def test_frankfurter_fetch_latest_and_range() -> None:
    latest_payload = json.dumps(
        {
            "amount": 1.0,
            "base": "EUR",
            "date": "2025-10-15",
            "rates": {"USD": 1.09, "GBP": 0.84, "JPY": 163.5},
        }
    )
    range_payload = json.dumps(
        {
            "amount": 1.0,
            "base": "EUR",
            "start_date": "2025-10-14",
            "end_date": "2025-10-15",
            "rates": {
                "2025-10-14": {"USD": 1.08, "GBP": 0.83},
                "2025-10-15": {"USD": 1.09, "GBP": 0.84},
            },
        }
    )

    session = MagicMock(spec=requests.Session)
    session.headers = {}
    session.get.side_effect = [
        _make_response(200, latest_payload),
        _make_response(200, range_payload),
    ]
    client = HttpClient(session=session)
    collector = FrankfurterCollector(client)

    res_latest = collector.fetch_latest(currencies=["USD", "EUR", "GBP", "JPY"])
    assert len(res_latest.rates) == 3
    assert {r.currency_code for r in res_latest.rates} == {"USD", "GBP", "JPY"}

    res_range = collector.fetch_range(date(2025, 10, 14), date(2025, 10, 15), currencies=["USD", "GBP"])
    assert len(res_range.rates) == 4


def test_frankfurter_invalid_formats_raise() -> None:
    session = MagicMock(spec=requests.Session)
    session.headers = {}
    client = HttpClient(session=session)
    collector = FrankfurterCollector(client)

    session.get.return_value = _make_response(200, "not-json")
    with pytest.raises(ParseError):
        collector.fetch_latest()

    session.get.return_value = _make_response(200, '{"date": "2025-10-15"}')
    with pytest.raises(UnexpectedFormatError):
        collector.fetch_latest()

    session.get.return_value = _make_response(200, '{"date": "2025-10-15", "rates": {"USD": -5}}')
    with pytest.raises(ParseError):
        collector.fetch_latest()


def test_cbr_html_and_xml_parsers() -> None:
    session = MagicMock(spec=requests.Session)
    session.headers = {}
    client = HttpClient(session=session)

    # HTML режим
    session.get.return_value = _make_response(200, SAMPLE_CBR_HTML)
    html_collector = CbrCollector(client, mode="html")
    html_res = html_collector.fetch_date(date(2025, 10, 15), currencies=["USD", "JPY", "EUR"])
    assert html_res.source_code == "cbr_html"
    rates_map = {r.currency_code: r for r in html_res.rates}
    assert rates_map["USD"].rate == pytest.approx(92.4567)
    assert rates_map["JPY"].nominal == 100
    assert rates_map["JPY"].rate == pytest.approx(0.615)

    # XML режим
    session.get.return_value = _make_response(200, SAMPLE_CBR_XML)
    xml_collector = CbrCollector(client, mode="xml")
    xml_res = xml_collector.fetch_date(date(2025, 10, 15), currencies=["USD", "JPY"])
    assert xml_res.source_code == "cbr_xml"
    assert len(xml_res.rates) == 2
    assert {r.currency_code: r.rate for r in xml_res.rates}["JPY"] == pytest.approx(0.615)


def test_cbr_unexpected_html_and_xml_raise() -> None:
    client = HttpClient()
    html_collector = CbrCollector(client, mode="html")
    with pytest.raises(UnexpectedFormatError):
        html_collector.parse_html("<html><body><p>Нет таблицы</p></body></html>", date(2025, 10, 15))

    xml_collector = CbrCollector(client, mode="xml")
    with pytest.raises(ParseError):
        xml_collector.parse_xml("<ValCurs><broken", date(2025, 10, 15))
    with pytest.raises(UnexpectedFormatError):
        xml_collector.parse_xml("<OtherRoot></OtherRoot>", date(2025, 10, 15))
