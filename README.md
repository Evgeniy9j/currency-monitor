# Сервис мониторинга курсов валют (Тема 3)

Практическая работа **«Сервис мониторинга данных»** — мониторинг и аналитика курсов валют по двум независимым источникам:
1. **Frankfurter API** (`https://api.frankfurter.dev/v1`) — REST JSON API Европейского центрального банка (базовая валюта `EUR`).
2. **ЦБ РФ (`cbr.ru`)** — парсинг ежедневной **HTML-таблицы** (`https://www.cbr.ru/currency_base/daily/`) с поддержкой альтернативного **XML-режима** (`https://www.cbr.ru/scripts/XML_daily.asp`), базовая валюта `RUB`.

---

## Возможности сервиса

- **Сбор данных**: два парсера (JSON API + HTML/XML), единый HTTP-клиент с обработкой сетевых сбоев, таймаутов и некорректных форматов, повторные попытки с экспоненциальной задержкой (`retry + backoff`) и файловый TTL-кэш.
- **Хранение (SQLite + миграции)**: 5 связанных таблиц с внешними ключами (`sources`, `currencies`, `exchange_rates`, `fetch_logs`, `alerts`) и таблица версий `schema_migrations`, управляемая миграциями из `migrations/`.
- **Анализ (pandas + matplotlib)**: динамика 5+ валют (по умолчанию 7: `USD`, `EUR`, `GBP`, `CNY`, `JPY`, `CHF`, `CAD`), скользящие средние (`SMA7`, `SMA14`), поиск выбросов (`Z-score` и `IQR`), корреляционная матрица Пирсона и **3 графика matplotlib**.
- **CLI (`click`)**: 9 команд (`init-db`, `add-currency`, `list-currencies`, `fetch`, `analyze`, `plot`, `export`, `notify`, `schedule`).
- **Качество кода**: аннотации типов, YAML-конфигурация + `.env`, ротируемое логирование, тесты `pytest` с покрытием > 80%.
- **Автоматизация**: `Dockerfile` + `docker-compose.yml`, планировщик `schedule` и отправка сводок/алертов в Telegram.

---

## Схема архитектуры

Полная документация с ER-диаграммой базы данных находится в [docs/architecture.md](docs/architecture.md).

```mermaid
flowchart LR
    FF[Frankfurter API JSON] --> HTTP[HttpClient: retry + timeout]
    CBR[ЦБ РФ HTML / XML] --> HTTP
    HTTP <--> CACHE[FileCache TTL]
    HTTP --> PARSERS[FrankfurterCollector / CbrCollector]
    PARSERS --> REPO[RateRepository + Migrations]
    REPO <--> DB[(SQLite: 5 таблиц)]
    REPO --> ANALYZER[CurrencyAnalyzer: pandas]
    ANALYZER --> CHARTS[ChartGenerator: 3 matplotlib PNG]
    ANALYZER --> EXPORT[Экспорт JSON / CSV]
    ANALYZER --> TG[TelegramNotifier]
    CLI[Click CLI] --> REPO
    SCHED[MonitoringScheduler] --> CLI
```

---

## Структура проекта

```text
currency_monitor/
├── config.yaml                  # Основной конфигурационный файл
├── .env.example                 # Шаблон переменных окружения (Telegram и др.)
├── Dockerfile                   # Образ приложения
├── docker-compose.yml           # Сервисы cli и scheduler
├── pyproject.toml               # Метаданные пакета и настройки pytest
├── requirements.txt             # Зависимости Python
├── docs/
│   └── architecture.md          # Подробная схема архитектуры и ER-диаграмма БД
├── migrations/
│   ├── 001_initial_schema.sql   # Базовые 4 таблицы + источники и 7 валют
│   └── 002_add_alerts_and_indexes.sql # Таблица alerts, поле notes и индексы
├── src/currency_monitor/
│   ├── config.py                # Загрузка YAML и .env в типизированные dataclass
│   ├── logging_config.py        # Настройка логирования (консоль + RotatingFileHandler)
│   ├── models.py                # Доменные модели
│   ├── service.py               # Фасад бизнес-логики
│   ├── cli.py                   # CLI на Click (9 команд)
│   ├── notifier.py              # Интеграция с Telegram Bot API
│   ├── scheduler.py             # Запуск мониторинга по расписанию
│   ├── collectors/              # HTTP-клиент, кэш, исключения, Frankfurter и ЦБ РФ
│   ├── storage/                 # SQLite, миграции, репозиторий
│   └── analytics/               # pandas-аналитика и 3 графика matplotlib
└── tests/                       # Автотесты pytest (25+ тестов)
```

---

## Установка и запуск

### 1. Создание виртуального окружения и установка зависимостей

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install -e . --no-deps
```

**Linux / macOS:**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e . --no-deps
```

*(Также можно запускать без установки пакета через `PYTHONPATH=src python -m currency_monitor ...`)*

### 2. Настройка конфигурации

Основные параметры задаются в `config.yaml`. Для включения уведомлений в Telegram скопируйте `.env.example` в `.env` и заполните токен бота и ID чата:

```env
TELEGRAM_BOT_TOKEN=123456789:ABCDEF...
TELEGRAM_CHAT_ID=987654321
TELEGRAM_ENABLED=true
```

---

## Примеры команд CLI

### 1. Инициализация БД и применение миграций
```bash
python -m currency_monitor init-db
```

### 2. Просмотр валют, источников и статуса миграций
```bash
python -m currency_monitor list-currencies
```

### 3. Добавление новой валюты (объекта мониторинга)
```bash
python -m currency_monitor add-currency TRY --name "Турецкая лира" --symbol "₺" --notes "Добавлена вручную"
```

### 4. Сбор данных из Frankfurter API и ЦБ РФ
```bash
# Загрузить историю за 30 дней из Frankfurter API
python -m currency_monitor fetch --source frankfurter --days 30

# Загрузить курсы ЦБ РФ (HTML-таблица) за последние 7 дней
python -m currency_monitor fetch --source cbr_html --days 7

# Загрузить данные за конкретный диапазон дат без использования кэша
python -m currency_monitor fetch --source all --start-date 2025-11-01 --end-date 2025-11-15 --no-cache
```

### 5. Аналитический отчёт (динамика 5+ валют, SMA, выбросы, корреляции)
```bash
python -m currency_monitor analyze --source frankfurter
python -m currency_monitor analyze --source cbr_html --currencies USD,EUR,GBP,CNY,JPY,CHF
```

### 6. Построение 3 графиков matplotlib
```bash
python -m currency_monitor plot --source frankfurter --focus USD
```
В каталоге `output/charts/` создаются три графика:
1. `*_01_dynamics_sma_outliers.png` — нормализованная динамика всех валют (база = 100) + курс выбранной валюты со скользящими средними `SMA(7)` / `SMA(14)` и отмеченными выбросами.
2. `*_02_correlation_heatmap.png` — тепловая карта корреляций Пирсона между валютами.
3. `*_03_volatility_and_returns.png` — распределение дневных процентных изменений (boxplot) и сравнительная волатильность валют.

### 7. Экспорт результатов в JSON и CSV
```bash
python -m currency_monitor export --format json --source frankfurter --output output/report.json
python -m currency_monitor export --format csv --source frankfurter --output output/rates.csv
```

### 8. Уведомление в Telegram
```bash
# Предпросмотр сообщения без отправки
python -m currency_monitor notify --source frankfurter --dry-run

# Реальная отправка в Telegram (при заполненном .env)
python -m currency_monitor notify --source frankfurter
```

### 9. Запуск по расписанию
```bash
# Разовый плановый цикл (сбор -> графики -> превью уведомления)
python -m currency_monitor schedule --source frankfurter --days 30 --run-once --dry-run-notify

# Непрерывная работа планировщика (ежедневно в 09:30)
python -m currency_monitor schedule --source all --daily-time 09:30 --days 30
```

---

## Веб-панель управления (один файл)

`web_panel.py` — локальная веб-панель без внешних зависимостей (только стандартная библиотека Python).
Все операции выполняются через тот же CLI `python -m currency_monitor`, поэтому логика и данные не дублируются.

```bash
# из каталога проекта
python3 web_panel.py                 # откроется http://127.0.0.1:8080
python3 web_panel.py --port 9000     # другой порт
python3 web_panel.py --no-browser    # не открывать браузер
```

Что доступно в интерфейсе:

- **Управление**: `init-db`, `list-currencies`, запуск **полного цикла** (init-db → fetch → analyze → plot → export → notify dry-run).
- **Сбор данных**: выбор источника (`all`, `frankfurter`, `cbr_html`, `cbr_xml`), глубина в днях, диапазон дат, флаг `--no-cache`.
- **Аналитика и графики**: `analyze` (с выбором валют) и `plot` (с валютой фокуса), галерея PNG из `output/charts/`.
- **Экспорт**: JSON (`output/report.json`) и CSV (`output/rates.csv`).
- **Telegram**: превью (`--dry-run`) и отправка, редактирование `TELEGRAM_*` в `.env` (токен не показывается).
- **Планировщик**: однократный цикл `schedule --run-once` с опциональным dry-run уведомления.
- **Мониторинг**: статус БД (курсы, валюты, алерты, источники, период, миграции), таблицы отчёта (статистика, выбросы, корреляции), история загрузок, хвост лога, добавление валюты.
- **Выполнение**: вывод команды в реальном времени, блокировка параллельных запусков, кнопка «Остановить».
- **Ошибки на панели**: сбойная команда показывает красный баннер с классификацией (`таймаут`, `нет сети`,
  `неожиданный формат`, `telegram`, `валидация`), пояснением что делать и деталями из вывода CLI;
  при сетевых сбоях автоматически запускается «Проверить связь» (Frankfurter, ЦБ РФ, Telegram — доступность и HTTP-код);
  если остановлен сам сервер панели, страница показывает баннер «Панель недоступна».
- **Проверка обработки ошибок**: 6 кнопок-демо, запускающих реальные сбойные сценарии
  (`нет сети`, `таймаут`, `неожиданный формат`, `неизвестный источник`, `неверный формат экспорта`, `неверный токен Telegram`).

Безопасность: сервер слушает только `127.0.0.1`, действия ограничены whitelist'ом, параметры валидируются
(источники, коды валют, даты, диапазоны), пути к графикам проверяются по списку файлов каталога.

Переопределения через переменные окружения (в дополнение к `config.yaml`):
`CURRENCY_MONITOR_DB_PATH`, `CURRENCY_MONITOR_LOG_LEVEL`, `CURRENCY_MONITOR_HTTP_TIMEOUT`,
`CURRENCY_MONITOR_HTTP_RETRIES`, `CURRENCY_MONITOR_HTTP_BACKOFF`, `CURRENCY_MONITOR_CACHE_DIR`,
`CURRENCY_MONITOR_CACHE_ENABLED`, `CURRENCY_MONITOR_FRANKFURTER_URL`, `CURRENCY_MONITOR_CBR_HTML_URL`,
`CURRENCY_MONITOR_CBR_XML_URL`, а также `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_ENABLED`.

---

## Тестирование и покрытие

```bash
pytest
```

Тесты проверяют:
- загрузку конфигурации и переопределение через переменные окружения;
- систему миграций SQLite, внешние ключи и CRUD репозитория;
- TTL-кэширование, экспоненциальные retry, обработку сетевых сбоев и таймаутов;
- парсинг Frankfurter API, HTML-таблицы и XML-ленты ЦБ РФ (включая негативные сценарии с битым форматом);
- расчёт динамики 5+ валют, скользящих средних, выбросов и корреляций в `pandas`;
- генерацию 3 PNG-графиков в `matplotlib`;
- отправку сообщений в Telegram (успех, ошибка API, `dry-run`), планировщик и все команды CLI.

---

## Запуск в Docker

```bash
# Сборка образа
docker compose build

# Инициализация БД и загрузка данных
docker compose run --rm cli init-db
docker compose run --rm cli fetch --source frankfurter --days 30
docker compose run --rm cli analyze --source frankfurter
docker compose run --rm cli plot --source frankfurter

# Запуск фонового планировщика по расписанию
docker compose up -d scheduler
```
