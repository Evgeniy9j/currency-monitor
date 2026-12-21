"""Парсер REST API Frankfurter (курсы Европейского центрального банка)."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date

from currency_monitor.collectors.exceptions import ParseError, UnexpectedFormatError
from currency_monitor.collectors.http_client import HttpClient
from currency_monitor.models import CurrencyRatePoint

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CollectionResult:
    """Результат работы парсера за один вызов."""

    source_code: str
    rates: list[CurrencyRatePoint]
    from_cache: bool


class FrankfurterCollector:
    """Сборщик курсов валют через JSON API Frankfurter (https://api.frankfurter.dev/v1)."""

    SOURCE_CODE = "frankfurter"

    def __init__(
        self,
        http_client: HttpClient,
        base_url: str = "https://api.frankfurter.dev/v1",
        base_currency: str = "EUR",
    ) -> None:
        self.http_client = http_client
        self.base_url = base_url.rstrip("/")
        self.base_currency = base_currency.upper().strip()

    def _prepare_symbols(self, currencies: list[str] | None) -> str | None:
        if not currencies:
            return None
        filtered = sorted({c.upper().strip() for c in currencies if c.upper().strip() != self.base_currency})
        return ",".join(filtered) if filtered else None

    def _parse_json(self, raw_text: str) -> dict[str, object]:
        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ParseError(f"Некорректный JSON от Frankfurter API: {exc}") from exc

        if not isinstance(data, dict):
            raise UnexpectedFormatError("Ожидался JSON-объект от Frankfurter API")
        if "rates" not in data or not isinstance(data["rates"], dict):
            raise UnexpectedFormatError("В ответе Frankfurter API отсутствует словарь 'rates'")
        return data

    def fetch_latest(
        self,
        currencies: list[str] | None = None,
        use_cache: bool = True,
    ) -> CollectionResult:
        """Получить последние актуальные курсы валют."""
        params: dict[str, str] = {"base": self.base_currency}
        symbols = self._prepare_symbols(currencies)
        if symbols:
            params["symbols"] = symbols

        response = self.http_client.get_text(f"{self.base_url}/latest", params=params, use_cache=use_cache)
        payload = self._parse_json(response.text)

        raw_date = payload.get("date")
        if not isinstance(raw_date, str):
            raise UnexpectedFormatError("В ответе Frankfurter API отсутствует строка 'date'")
        try:
            rate_date = date.fromisoformat(raw_date)
        except ValueError as exc:
            raise ParseError(f"Некорректная дата в ответе Frankfurter: {raw_date!r}") from exc

        rates_dict = payload["rates"]
        assert isinstance(rates_dict, dict)
        points = self._extract_day_rates(rate_date, rates_dict)
        logger.info("Frankfurter latest (%s): получено %d курсов.", rate_date, len(points))
        return CollectionResult(source_code=self.SOURCE_CODE, rates=points, from_cache=response.from_cache)

    def fetch_date(
        self,
        target_date: date,
        currencies: list[str] | None = None,
        use_cache: bool = True,
    ) -> CollectionResult:
        """Получить курсы валют на конкретную дату."""
        params: dict[str, str] = {"base": self.base_currency}
        symbols = self._prepare_symbols(currencies)
        if symbols:
            params["symbols"] = symbols

        url = f"{self.base_url}/{target_date.isoformat()}"
        response = self.http_client.get_text(url, params=params, use_cache=use_cache)
        payload = self._parse_json(response.text)

        raw_date = payload.get("date")
        if not isinstance(raw_date, str):
            raise UnexpectedFormatError("В ответе Frankfurter API отсутствует поле 'date'")
        try:
            parsed_date = date.fromisoformat(raw_date)
        except ValueError as exc:
            raise ParseError(f"Некорректная дата в ответе Frankfurter: {raw_date!r}") from exc

        rates_dict = payload["rates"]
        assert isinstance(rates_dict, dict)
        points = self._extract_day_rates(parsed_date, rates_dict)
        return CollectionResult(source_code=self.SOURCE_CODE, rates=points, from_cache=response.from_cache)

    def fetch_range(
        self,
        start_date: date,
        end_date: date,
        currencies: list[str] | None = None,
        use_cache: bool = True,
    ) -> CollectionResult:
        """Получить исторический ряд курсов валют за диапазон дат одним запросом."""
        if start_date > end_date:
            raise ValueError("Дата начала не может быть позже даты окончания")
        if start_date == end_date:
            return self.fetch_date(start_date, currencies=currencies, use_cache=use_cache)

        params: dict[str, str] = {"base": self.base_currency}
        symbols = self._prepare_symbols(currencies)
        if symbols:
            params["symbols"] = symbols

        url = f"{self.base_url}/{start_date.isoformat()}..{end_date.isoformat()}"
        response = self.http_client.get_text(url, params=params, use_cache=use_cache)
        payload = self._parse_json(response.text)

        rates_by_date = payload["rates"]
        assert isinstance(rates_by_date, dict)

        points: list[CurrencyRatePoint] = []
        for raw_day, day_rates in sorted(rates_by_date.items()):
            if not isinstance(day_rates, dict):
                raise UnexpectedFormatError(f"Ожидался словарь курсов для даты {raw_day!r}")
            try:
                parsed_date = date.fromisoformat(str(raw_day))
            except ValueError as exc:
                raise ParseError(f"Некорректная дата в временном ряде Frankfurter: {raw_day!r}") from exc
            points.extend(self._extract_day_rates(parsed_date, day_rates))

        if not points:
            raise UnexpectedFormatError("Frankfurter API вернул пустой список курсов за указанный период")

        logger.info(
            "Frankfurter range (%s..%s): получено %d записей (cache=%s).",
            start_date,
            end_date,
            len(points),
            response.from_cache,
        )
        return CollectionResult(source_code=self.SOURCE_CODE, rates=points, from_cache=response.from_cache)

    def _extract_day_rates(self, rate_date: date, day_rates: dict[object, object]) -> list[CurrencyRatePoint]:
        points: list[CurrencyRatePoint] = []
        for raw_code, raw_value in day_rates.items():
            code = str(raw_code).upper().strip()
            if not isinstance(raw_value, (int, float)) or isinstance(raw_value, bool) or raw_value <= 0:
                raise ParseError(f"Некорректное значение курса для {code} на {rate_date}: {raw_value!r}")
            points.append(
                CurrencyRatePoint(
                    source_code=self.SOURCE_CODE,
                    currency_code=code,
                    base_currency=self.base_currency,
                    rate_date=rate_date,
                    rate=float(raw_value),
                    nominal=1,
                )
            )
        if not points:
            raise UnexpectedFormatError(f"Отсутствуют курсы валют на дату {rate_date}")
        return points
