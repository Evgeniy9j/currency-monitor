"""Репозиторий для работы с таблицами источников, валют, курсов, логов и алертов."""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any

import pandas as pd

from currency_monitor.models import CurrencyRatePoint, CurrencyRecord, SourceRecord
from currency_monitor.storage.database import Database

logger = logging.getLogger(__name__)


class RateRepository:
    """CRUD-операции и аналитические выборки поверх SQLite."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def get_source_by_code(self, code: str) -> SourceRecord | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT id, code, name, source_type, base_url, base_currency FROM sources WHERE code = ?",
                (code,),
            ).fetchone()
        if row is None:
            return None
        return SourceRecord(
            id=int(row["id"]),
            code=str(row["code"]),
            name=str(row["name"]),
            source_type=str(row["source_type"]),
            base_url=str(row["base_url"]),
            base_currency=str(row["base_currency"]),
        )

    def list_sources(self) -> list[SourceRecord]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT id, code, name, source_type, base_url, base_currency FROM sources ORDER BY id ASC"
            ).fetchall()
        return [
            SourceRecord(
                id=int(r["id"]),
                code=str(r["code"]),
                name=str(r["name"]),
                source_type=str(r["source_type"]),
                base_url=str(r["base_url"]),
                base_currency=str(r["base_currency"]),
            )
            for r in rows
        ]

    def ensure_source(
        self,
        code: str,
        name: str,
        source_type: str,
        base_url: str,
        base_currency: str,
    ) -> SourceRecord:
        existing = self.get_source_by_code(code)
        if existing is not None:
            return existing
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO sources (code, name, source_type, base_url, base_currency)
                VALUES (?, ?, ?, ?, ?)
                """,
                (code, name, source_type, base_url, base_currency.upper()),
            )
        source = self.get_source_by_code(code)
        assert source is not None
        return source

    def add_currency(
        self,
        code: str,
        name: str,
        symbol: str = "",
        notes: str = "",
        is_active: bool = True,
    ) -> CurrencyRecord:
        """Добавить новую валюту или обновить существующую."""
        normalized_code = code.upper().strip()
        if not normalized_code or len(normalized_code) != 3 or not normalized_code.isalpha():
            raise ValueError(f"Код валюты должен состоять из 3 латинских букв (ISO 4217), получено: {code!r}")

        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO currencies (code, name, symbol, is_active, notes)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET
                    name = excluded.name,
                    symbol = CASE WHEN excluded.symbol != '' THEN excluded.symbol ELSE currencies.symbol END,
                    is_active = excluded.is_active,
                    notes = CASE WHEN excluded.notes != '' THEN excluded.notes ELSE currencies.notes END
                """,
                (normalized_code, name.strip() or normalized_code, symbol.strip(), int(is_active), notes.strip()),
            )
            row = conn.execute(
                "SELECT id, code, name, symbol, is_active, notes FROM currencies WHERE code = ?",
                (normalized_code,),
            ).fetchone()

        assert row is not None
        logger.info("Валюта %s (%s) сохранена в БД.", row["code"], row["name"])
        return CurrencyRecord(
            id=int(row["id"]),
            code=str(row["code"]),
            name=str(row["name"]),
            symbol=str(row["symbol"]),
            is_active=bool(row["is_active"]),
            notes=str(row["notes"]),
        )

    def get_currency_by_code(self, code: str) -> CurrencyRecord | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT id, code, name, symbol, is_active, notes FROM currencies WHERE code = ?",
                (code.upper().strip(),),
            ).fetchone()
        if row is None:
            return None
        return CurrencyRecord(
            id=int(row["id"]),
            code=str(row["code"]),
            name=str(row["name"]),
            symbol=str(row["symbol"]),
            is_active=bool(row["is_active"]),
            notes=str(row["notes"]),
        )

    def list_currencies(self, active_only: bool = False) -> list[CurrencyRecord]:
        query = "SELECT id, code, name, symbol, is_active, notes FROM currencies"
        if active_only:
            query += " WHERE is_active = 1"
        query += " ORDER BY code ASC"
        with self.db.connect() as conn:
            rows = conn.execute(query).fetchall()
        return [
            CurrencyRecord(
                id=int(r["id"]),
                code=str(r["code"]),
                name=str(r["name"]),
                symbol=str(r["symbol"]),
                is_active=bool(r["is_active"]),
                notes=str(r["notes"]),
            )
            for r in rows
        ]

    def save_rates(self, rates: list[CurrencyRatePoint]) -> int:
        """Пакетно сохранить курсы валют (upsert по источнику, валюте, базовой валюте и дате)."""
        if not rates:
            return 0

        saved = 0
        with self.db.connect() as conn:
            source_cache: dict[str, int] = {}
            currency_cache: dict[str, int] = {}

            for point in rates:
                if point.source_code not in source_cache:
                    s_row = conn.execute(
                        "SELECT id FROM sources WHERE code = ?", (point.source_code,)
                    ).fetchone()
                    if s_row is None:
                        raise ValueError(f"Неизвестный источник данных: {point.source_code}")
                    source_cache[point.source_code] = int(s_row["id"])

                cur_code = point.currency_code.upper().strip()
                if cur_code not in currency_cache:
                    c_row = conn.execute(
                        "SELECT id FROM currencies WHERE code = ?", (cur_code,)
                    ).fetchone()
                    if c_row is None:
                        conn.execute(
                            "INSERT INTO currencies (code, name, symbol, is_active) VALUES (?, ?, '', 1)",
                            (cur_code, point.currency_name or cur_code),
                        )
                        c_row = conn.execute(
                            "SELECT id FROM currencies WHERE code = ?", (cur_code,)
                        ).fetchone()
                    assert c_row is not None
                    currency_cache[cur_code] = int(c_row["id"])

                conn.execute(
                    """
                    INSERT INTO exchange_rates (
                        source_id, currency_id, base_currency, rate_date, rate, nominal, fetched_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, datetime('now'))
                    ON CONFLICT(source_id, currency_id, base_currency, rate_date) DO UPDATE SET
                        rate = excluded.rate,
                        nominal = excluded.nominal,
                        fetched_at = datetime('now')
                    """,
                    (
                        source_cache[point.source_code],
                        currency_cache[cur_code],
                        point.base_currency.upper(),
                        point.rate_date.isoformat(),
                        float(point.rate),
                        int(point.nominal),
                    ),
                )
                saved += 1

        logger.info("Сохранено записей курсов валют: %d", saved)
        return saved

    def log_fetch(
        self,
        source_code: str,
        started_at: datetime,
        finished_at: datetime,
        status: str,
        records_saved: int,
        from_cache: bool = False,
        error_message: str | None = None,
    ) -> int:
        """Записать результат попытки сбора данных в таблицу fetch_logs."""
        source = self.get_source_by_code(source_code)
        if source is None:
            raise ValueError(f"Неизвестный источник данных: {source_code}")

        with self.db.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO fetch_logs (
                    source_id, started_at, finished_at, status, records_saved, from_cache, error_message
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source.id,
                    started_at.isoformat(timespec="seconds"),
                    finished_at.isoformat(timespec="seconds"),
                    status,
                    records_saved,
                    int(from_cache),
                    error_message,
                ),
            )
            return int(cursor.lastrowid or 0)

    def get_recent_fetch_logs(self, limit: int = 10) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT fl.id, s.code AS source_code, fl.started_at, fl.finished_at,
                       fl.status, fl.records_saved, fl.from_cache, fl.error_message
                FROM fetch_logs fl
                JOIN sources s ON s.id = fl.source_id
                ORDER BY fl.id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def load_rates_dataframe(
        self,
        source_code: str | None = None,
        currencies: list[str] | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> pd.DataFrame:
        """Выгрузить курсы валют из БД в pandas.DataFrame."""
        conditions: list[str] = []
        params: list[Any] = []

        if source_code:
            conditions.append("s.code = ?")
            params.append(source_code)
        if currencies:
            normalized = [c.upper().strip() for c in currencies]
            placeholders = ",".join("?" for _ in normalized)
            conditions.append(f"c.code IN ({placeholders})")
            params.extend(normalized)
        if start_date:
            conditions.append("er.rate_date >= ?")
            params.append(start_date.isoformat())
        if end_date:
            conditions.append("er.rate_date <= ?")
            params.append(end_date.isoformat())

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        query = f"""
            SELECT
                er.rate_date,
                s.code AS source_code,
                c.code AS currency_code,
                c.name AS currency_name,
                er.base_currency,
                er.rate,
                er.nominal,
                er.fetched_at
            FROM exchange_rates er
            JOIN sources s ON s.id = er.source_id
            JOIN currencies c ON c.id = er.currency_id
            {where_clause}
            ORDER BY er.rate_date ASC, c.code ASC
        """

        with self.db.connect() as conn:
            df = pd.read_sql_query(query, conn, params=params)

        if not df.empty:
            df["rate_date"] = pd.to_datetime(df["rate_date"])
            df["rate"] = df["rate"].astype(float)
        return df

    def save_alert(
        self,
        source_code: str,
        currency_code: str,
        rate_date: date,
        rate: float,
        z_score: float,
        message: str,
        sent_to_telegram: bool = False,
    ) -> int:
        """Сохранить выявленный выброс в таблицу alerts."""
        source = self.get_source_by_code(source_code)
        currency = self.get_currency_by_code(currency_code)
        if source is None or currency is None:
            raise ValueError(f"Источник ({source_code}) или валюта ({currency_code}) не найдены")

        with self.db.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO alerts (
                    source_id, currency_id, rate_date, rate, z_score, message, sent_to_telegram
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_id, currency_id, rate_date) DO UPDATE SET
                    rate = excluded.rate,
                    z_score = excluded.z_score,
                    message = excluded.message,
                    sent_to_telegram = MAX(alerts.sent_to_telegram, excluded.sent_to_telegram)
                """,
                (
                    source.id,
                    currency.id,
                    rate_date.isoformat(),
                    float(rate),
                    float(z_score),
                    message,
                    int(sent_to_telegram),
                ),
            )
            return int(cursor.lastrowid or 0)

    def mark_alerts_sent(self, alert_ids: list[int]) -> None:
        if not alert_ids:
            return
        placeholders = ",".join("?" for _ in alert_ids)
        with self.db.connect() as conn:
            conn.execute(
                f"UPDATE alerts SET sent_to_telegram = 1 WHERE id IN ({placeholders})",
                alert_ids,
            )

    def get_alerts(self, unsent_only: bool = False, limit: int = 50) -> list[dict[str, Any]]:
        where_clause = "WHERE a.sent_to_telegram = 0" if unsent_only else ""
        query = f"""
            SELECT a.id, s.code AS source_code, c.code AS currency_code,
                   a.rate_date, a.rate, a.z_score, a.message, a.sent_to_telegram, a.created_at
            FROM alerts a
            JOIN sources s ON s.id = a.source_id
            JOIN currencies c ON c.id = a.currency_id
            {where_clause}
            ORDER BY a.rate_date DESC, ABS(a.z_score) DESC
            LIMIT ?
        """
        with self.db.connect() as conn:
            rows = conn.execute(query, (limit,)).fetchall()
        return [dict(r) for r in rows]

    def count_rates(self, source_code: str | None = None) -> int:
        with self.db.connect() as conn:
            if source_code:
                row = conn.execute(
                    """
                    SELECT COUNT(*) AS cnt
                    FROM exchange_rates er
                    JOIN sources s ON s.id = er.source_id
                    WHERE s.code = ?
                    """,
                    (source_code,),
                ).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) AS cnt FROM exchange_rates").fetchone()
        return int(row["cnt"]) if row else 0
