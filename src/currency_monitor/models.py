"""Общие доменные модели данных."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime


@dataclass(frozen=True)
class CurrencyRatePoint:
    """Единичное наблюдение курса валюты от источника."""

    source_code: str
    currency_code: str
    base_currency: str
    rate_date: date
    rate: float
    nominal: int = 1
    currency_name: str = ""


@dataclass(frozen=True)
class CurrencyRecord:
    """Запись отслеживаемой валюты в БД."""

    id: int
    code: str
    name: str
    symbol: str
    is_active: bool
    notes: str = ""


@dataclass(frozen=True)
class SourceRecord:
    """Запись источника данных в БД."""

    id: int
    code: str
    name: str
    source_type: str
    base_url: str
    base_currency: str


@dataclass(frozen=True)
class FetchLogRecord:
    """Журнал попытки сбора данных."""

    id: int
    source_id: int
    started_at: datetime
    finished_at: datetime
    status: str
    records_saved: int
    from_cache: bool
    error_message: str | None = None
