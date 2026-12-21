-- 001_initial_schema.sql
-- Создание базовой реляционной схемы из четырёх связанных таблиц

CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    source_type TEXT NOT NULL CHECK (source_type IN ('api', 'html', 'xml', 'csv')),
    base_url TEXT NOT NULL,
    base_currency TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS currencies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    symbol TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS exchange_rates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL,
    currency_id INTEGER NOT NULL,
    base_currency TEXT NOT NULL,
    rate_date TEXT NOT NULL,
    rate REAL NOT NULL CHECK (rate > 0),
    nominal INTEGER NOT NULL DEFAULT 1 CHECK (nominal > 0),
    fetched_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (source_id) REFERENCES sources (id) ON DELETE CASCADE,
    FOREIGN KEY (currency_id) REFERENCES currencies (id) ON DELETE CASCADE,
    UNIQUE (source_id, currency_id, base_currency, rate_date)
);

CREATE TABLE IF NOT EXISTS fetch_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('success', 'error', 'partial')),
    records_saved INTEGER NOT NULL DEFAULT 0,
    from_cache INTEGER NOT NULL DEFAULT 0 CHECK (from_cache IN (0, 1)),
    error_message TEXT,
    FOREIGN KEY (source_id) REFERENCES sources (id) ON DELETE CASCADE
);

-- Базовые источники данных
INSERT OR IGNORE INTO sources (code, name, source_type, base_url, base_currency) VALUES
    ('frankfurter', 'Frankfurter ECB API', 'api', 'https://api.frankfurter.dev/v1', 'EUR'),
    ('cbr_html', 'ЦБ РФ (HTML таблица)', 'html', 'https://www.cbr.ru/currency_base/daily/', 'RUB'),
    ('cbr_xml', 'ЦБ РФ (XML лента)', 'xml', 'https://www.cbr.ru/scripts/XML_daily.asp', 'RUB');

-- Базовый набор из 7 отслеживаемых валют
INSERT OR IGNORE INTO currencies (code, name, symbol, is_active) VALUES
    ('USD', 'Доллар США', '$', 1),
    ('EUR', 'Евро', '€', 1),
    ('GBP', 'Фунт стерлингов', '£', 1),
    ('CNY', 'Китайский юань', '¥', 1),
    ('JPY', 'Японская иена', '¥', 1),
    ('CHF', 'Швейцарский франк', 'CHF', 1),
    ('CAD', 'Канадский доллар', 'C$', 1);
