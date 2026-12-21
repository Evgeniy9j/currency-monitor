"""Иерархия исключений для модуля сбора данных."""

from __future__ import annotations


class CollectorError(Exception):
    """Базовое исключение всех ошибок сбора и парсинга данных."""


class NetworkError(CollectorError):
    """Сбой сетевого соединения или HTTP-ошибка сервера."""


class RequestTimeoutError(NetworkError):
    """Превышен таймаут ожидания ответа от внешнего ресурса."""


class UnexpectedFormatError(CollectorError):
    """Внешний источник вернул ответ в неожиданном формате."""


class ParseError(UnexpectedFormatError):
    """Ошибка разбора структуры JSON / HTML / XML или преобразования значений."""
