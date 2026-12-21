"""Парсер ежедневных официальных курсов ЦБ РФ (HTML-таблица и XML-лента cbr.ru)."""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from datetime import date, timedelta

from bs4 import BeautifulSoup

from currency_monitor.collectors.exceptions import ParseError, UnexpectedFormatError
from currency_monitor.collectors.frankfurter import CollectionResult
from currency_monitor.collectors.http_client import HttpClient
from currency_monitor.models import CurrencyRatePoint

logger = logging.getLogger(__name__)


def _parse_russian_float(raw_value: str) -> float:
    cleaned = raw_value.strip().replace("\xa0", "").replace(" ", "").replace(",", ".")
    try:
        value = float(cleaned)
    except ValueError as exc:
        raise ParseError(f"Не удалось преобразовать курс ЦБ РФ в число: {raw_value!r}") from exc
    if value <= 0:
        raise ParseError(f"Курс ЦБ РФ должен быть положительным, получено: {value}")
    return value


class CbrCollector:
    """Сборщик ежедневных курсов валют Центрального банка РФ (cbr.ru)."""

    def __init__(
        self,
        http_client: HttpClient,
        mode: str = "html",
        html_url: str = "https://www.cbr.ru/currency_base/daily/",
        xml_url: str = "https://www.cbr.ru/scripts/XML_daily.asp",
        base_currency: str = "RUB",
    ) -> None:
        normalized_mode = mode.lower().strip()
        if normalized_mode not in {"html", "xml"}:
            raise ValueError(f"Неподдерживаемый режим парсера ЦБ РФ: {mode!r} (ожидается 'html' или 'xml')")
        self.http_client = http_client
        self.mode = normalized_mode
        self.html_url = html_url
        self.xml_url = xml_url
        self.base_currency = base_currency.upper().strip()

    @property
    def source_code(self) -> str:
        return "cbr_html" if self.mode == "html" else "cbr_xml"

    def parse_html(
        self,
        html_text: str,
        target_date: date,
        currencies: list[str] | None = None,
    ) -> list[CurrencyRatePoint]:
        """Разобрать HTML-страницу официальных курсов валют cbr.ru."""
        soup = BeautifulSoup(html_text, "html.parser")
        table = soup.find("table", class_="data")
        if table is None:
            raise UnexpectedFormatError("На HTML-странице ЦБ РФ не найдена таблица курсов <table class='data'>")

        allowed = {c.upper().strip() for c in currencies} if currencies else None
        rows = table.find_all("tr")
        points: list[CurrencyRatePoint] = []

        for row in rows[1:]:
            cells = [cell.get_text(strip=True) for cell in row.find_all("td")]
            if not cells:
                continue
            if len(cells) < 5:
                raise UnexpectedFormatError(
                    f"Неожиданное число столбцов в таблице ЦБ РФ ({len(cells)} < 5): {cells}"
                )

            char_code = cells[1].upper().strip()
            if allowed is not None and char_code not in allowed:
                continue

            try:
                nominal = int(cells[2].replace(" ", "").replace("\xa0", ""))
            except ValueError as exc:
                raise ParseError(f"Некорректный номинал для {char_code}: {cells[2]!r}") from exc
            if nominal <= 0:
                raise ParseError(f"Номинал должен быть > 0 для {char_code}: {nominal}")

            currency_name = cells[3].strip()
            total_value = _parse_russian_float(cells[4])
            unit_rate = round(total_value / nominal, 6)

            points.append(
                CurrencyRatePoint(
                    source_code=self.source_code,
                    currency_code=char_code,
                    base_currency=self.base_currency,
                    rate_date=target_date,
                    rate=unit_rate,
                    nominal=nominal,
                    currency_name=currency_name,
                )
            )

        if not points:
            raise UnexpectedFormatError(f"Не удалось извлечь ни одного курса из HTML ЦБ РФ за {target_date}")

        return points

    def parse_xml(
        self,
        xml_text: str,
        target_date: date,
        currencies: list[str] | None = None,
    ) -> list[CurrencyRatePoint]:
        """Разобрать XML-ленту официальных курсов валют cbr.ru."""
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError as exc:
            raise ParseError(f"Некорректный XML от ЦБ РФ: {exc}") from exc

        if root.tag != "ValCurs":
            raise UnexpectedFormatError(f"Ожидался корневой тег <ValCurs>, получено <{root.tag}>")

        allowed = {c.upper().strip() for c in currencies} if currencies else None
        points: list[CurrencyRatePoint] = []

        for valute in root.findall("Valute"):
            char_code_el = valute.find("CharCode")
            nominal_el = valute.find("Nominal")
            name_el = valute.find("Name")
            value_el = valute.find("Value")

            if any(el is None or not (el.text or "").strip() for el in (char_code_el, nominal_el, value_el)):
                raise UnexpectedFormatError("В элементе <Valute> отсутствуют обязательные поля")

            assert char_code_el is not None and nominal_el is not None and value_el is not None
            char_code = (char_code_el.text or "").upper().strip()
            if allowed is not None and char_code not in allowed:
                continue

            try:
                nominal = int((nominal_el.text or "").strip())
            except ValueError as exc:
                raise ParseError(f"Некорректный номинал в XML ЦБ РФ для {char_code}") from exc
            if nominal <= 0:
                raise ParseError(f"Номинал должен быть > 0 для {char_code}: {nominal}")

            total_value = _parse_russian_float(value_el.text or "")
            unit_rate = round(total_value / nominal, 6)
            currency_name = (name_el.text or "").strip() if name_el is not None else char_code

            points.append(
                CurrencyRatePoint(
                    source_code=self.source_code,
                    currency_code=char_code,
                    base_currency=self.base_currency,
                    rate_date=target_date,
                    rate=unit_rate,
                    nominal=nominal,
                    currency_name=currency_name,
                )
            )

        if not points:
            raise UnexpectedFormatError(f"Не удалось извлечь курсы из XML ЦБ РФ за {target_date}")

        return points

    def fetch_date(
        self,
        target_date: date,
        currencies: list[str] | None = None,
        use_cache: bool = True,
    ) -> CollectionResult:
        """Загрузить и разобрать курсы ЦБ РФ на указанную дату."""
        if self.mode == "html":
            params = {
                "UniDbQuery.Posted": "True",
                "UniDbQuery.To": target_date.strftime("%d.%m.%Y"),
            }
            response = self.http_client.get_text(
                self.html_url,
                params=params,
                use_cache=use_cache,
                encoding="utf-8",
            )
            points = self.parse_html(response.text, target_date=target_date, currencies=currencies)
        else:
            params = {"date_req": target_date.strftime("%d/%m/%Y")}
            response = self.http_client.get_text(
                self.xml_url,
                params=params,
                use_cache=use_cache,
                encoding="windows-1251",
            )
            points = self.parse_xml(response.text, target_date=target_date, currencies=currencies)

        logger.info(
            "ЦБ РФ (%s, %s): получено %d курсов (cache=%s).",
            self.mode,
            target_date,
            len(points),
            response.from_cache,
        )
        return CollectionResult(source_code=self.source_code, rates=points, from_cache=response.from_cache)

    def fetch_range(
        self,
        start_date: date,
        end_date: date,
        currencies: list[str] | None = None,
        use_cache: bool = True,
    ) -> CollectionResult:
        """Загрузить курсы ЦБ РФ за диапазон дат (по дням, с кэшированием)."""
        if start_date > end_date:
            raise ValueError("Дата начала не может быть позже даты окончания")

        all_points: list[CurrencyRatePoint] = []
        all_cached = True
        current = start_date
        while current <= end_date:
            result = self.fetch_date(current, currencies=currencies, use_cache=use_cache)
            all_points.extend(result.rates)
            all_cached = all_cached and result.from_cache
            current += timedelta(days=1)

        return CollectionResult(source_code=self.source_code, rates=all_points, from_cache=all_cached)
