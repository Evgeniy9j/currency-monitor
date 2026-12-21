-- 002_add_alerts_and_indexes.sql
-- Добавление таблицы алертов по выбросам, поля notes для валют и индексов для ускорения аналитики

ALTER TABLE currencies ADD COLUMN notes TEXT NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL,
    currency_id INTEGER NOT NULL,
    rate_date TEXT NOT NULL,
    rate REAL NOT NULL,
    z_score REAL NOT NULL,
    message TEXT NOT NULL,
    sent_to_telegram INTEGER NOT NULL DEFAULT 0 CHECK (sent_to_telegram IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (source_id) REFERENCES sources (id) ON DELETE CASCADE,
    FOREIGN KEY (currency_id) REFERENCES currencies (id) ON DELETE CASCADE,
    UNIQUE (source_id, currency_id, rate_date)
);

CREATE INDEX IF NOT EXISTS idx_exchange_rates_date
    ON exchange_rates (rate_date);

CREATE INDEX IF NOT EXISTS idx_exchange_rates_source_currency_date
    ON exchange_rates (source_id, currency_id, rate_date);

CREATE INDEX IF NOT EXISTS idx_fetch_logs_source_started
    ON fetch_logs (source_id, started_at);

CREATE INDEX IF NOT EXISTS idx_alerts_sent_created
    ON alerts (sent_to_telegram, created_at);
