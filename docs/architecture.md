# Архитектура сервиса мониторинга курсов валют

## 1. Компонентная схема

```mermaid
flowchart LR
    subgraph Sources["Внешние источники данных"]
        FF["Frankfurter REST API\n(JSON, база EUR)"]
        CBR["ЦБ РФ cbr.ru\n(HTML-таблица / XML-лента, база RUB)"]
    end

    subgraph Collectors["Слой сбора данных (collectors)"]
        HTTP["HttpClient\n(таймауты, retry + backoff)"]
        CACHE["FileCache\n(JSON TTL-кэш)"]
        P_FF["FrankfurterCollector"]
        P_CBR["CbrCollector\n(BeautifulSoup / ElementTree)"]
    end

    subgraph Storage["Слой хранения (storage)"]
        MIG["MigrationRunner\n(migrations/*.sql)"]
        DB[("SQLite\n5 связанных таблиц")]
        REPO["RateRepository"]
    end

    subgraph Analytics["Аналитика и визуализация (analytics)"]
        PD["CurrencyAnalyzer (pandas)\nДинамика, SMA, Z-score/IQR, корреляции"]
        PLT["ChartGenerator (matplotlib)\n3 PNG-графика"]
    end

    subgraph Interfaces["Интерфейсы и автоматизация"]
        CLI["Click CLI (9 команд)"]
        SCHED["MonitoringScheduler\n(schedule)"]
        TG["TelegramNotifier\n(Bot API)"]
        EXP["Экспорт JSON / CSV"]
    end

    FF --> HTTP
    CBR --> HTTP
    HTTP <--> CACHE
    HTTP --> P_FF
    HTTP --> P_CBR
    P_FF --> REPO
    P_CBR --> REPO
    MIG --> DB
    REPO <--> DB
    REPO --> PD
    PD --> PLT
    PD --> EXP
    PD --> TG
    CLI --> REPO
    CLI --> PD
    CLI --> PLT
    CLI --> EXP
    CLI --> TG
    SCHED --> CLI
```

## 2. ER-диаграмма базы данных SQLite

```mermaid
erDiagram
    sources ||--o{ exchange_rates : "предоставляет"
    currencies ||--o{ exchange_rates : "измеряется"
    sources ||--o{ fetch_logs : "журналируется"
    sources ||--o{ alerts : "генерирует"
    currencies ||--o{ alerts : "отслеживается"

    sources {
        INTEGER id PK
        TEXT code UK
        TEXT name
        TEXT source_type
        TEXT base_url
        TEXT base_currency
        TEXT created_at
    }

    currencies {
        INTEGER id PK
        TEXT code UK
        TEXT name
        TEXT symbol
        INTEGER is_active
        TEXT notes
        TEXT created_at
    }

    exchange_rates {
        INTEGER id PK
        INTEGER source_id FK
        INTEGER currency_id FK
        TEXT base_currency
        TEXT rate_date
        REAL rate
        INTEGER nominal
        TEXT fetched_at
    }

    fetch_logs {
        INTEGER id PK
        INTEGER source_id FK
        TEXT started_at
        TEXT finished_at
        TEXT status
        INTEGER records_saved
        INTEGER from_cache
        TEXT error_message
    }

    alerts {
        INTEGER id PK
        INTEGER source_id FK
        INTEGER currency_id FK
        TEXT rate_date
        REAL rate
        REAL z_score
        TEXT message
        INTEGER sent_to_telegram
        TEXT created_at
    }

    schema_migrations {
        INTEGER version PK
        TEXT filename UK
        TEXT applied_at
    }
```

## 3. Поток данных

1. **Конфигурация (`config.py`)** загружает параметры из `config.yaml` и переопределения из `.env`.
2. **Миграции (`storage/migrations.py`)** последовательно применяют SQL-скрипты из `migrations/` и фиксируют версии в `schema_migrations`.
3. **Сбор данных (`collectors/`)**:
   - `HttpClient` проверяет локальный файловый TTL-кэш; при промахе выполняет запрос с контролем таймаута и экспоненциальными повторами (`retry`).
   - `FrankfurterCollector` разбирает JSON-ответы REST API (включая диапазоны дат).
   - `CbrCollector` разбирает HTML-таблицу (`BeautifulSoup`) или XML-ленту (`ElementTree`) с сайта ЦБ РФ, пересчитывая курс на 1 единицу валюты.
4. **Хранение (`storage/repository.py`)** выполняет идемпотентный `UPSERT` в `exchange_rates` и фиксирует попытку загрузки в `fetch_logs`.
5. **Анализ (`analytics/analyzer.py`)** в `pandas` рассчитывает статистику динамики 5+ валют, скользящие средние (SMA 7 / SMA 14), выбросы (Z-score + IQR) и матрицу корреляций Пирсона.
6. **Визуализация (`analytics/charts.py`)** строит 3 графика `matplotlib` и сохраняет PNG в `output/charts/`.
7. **Автоматизация (`scheduler.py`, `notifier.py`, Docker)** обеспечивает регулярный запуск по расписанию и отправку сводок и алертов в Telegram.
