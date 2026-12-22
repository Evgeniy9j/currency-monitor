#!/usr/bin/env python3
"""Веб-панель управления сервисом мониторинга курсов валют.

Однофайловое приложение: используется только стандартная библиотека Python,
все операции выполняются через существующий CLI ``python -m currency_monitor``.

Запуск:
    python3 web_panel.py                    # http://127.0.0.1:8080
    python3 web_panel.py --port 9000
    python3 web_panel.py --no-browser
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

# --------------------------------------------------------------------------- #
# Пути и константы проекта
# --------------------------------------------------------------------------- #

ROOT = Path(__file__).resolve().parent
if not (ROOT / "config.yaml").exists() and (ROOT / "currency_monitor" / "config.yaml").exists():
    ROOT = ROOT / "currency_monitor"

DB_PATH = ROOT / "data" / "currency_monitor.db"
LOG_PATH = ROOT / "logs" / "currency_monitor.log"
OUTPUT_DIR = ROOT / "output"
CHARTS_DIR = OUTPUT_DIR / "charts"
ENV_PATH = ROOT / ".env"
CONFIG_PATH = ROOT / "config.yaml"

# Порт, на котором работает панель (используется в демо-действиях)
PANEL_PORT = 8080

FETCH_SOURCES = ("all", "frankfurter", "cbr", "cbr_html", "cbr_xml")
DATA_SOURCES = ("frankfurter", "cbr_html", "cbr_xml")
CODE_RE = re.compile(r"^[A-Za-z0-9]{2,12}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TOKEN_RE = re.compile(r"^\d{6,}:[A-Za-z0-9_-]{20,}$")
CHAT_RE = re.compile(r"^-?\d{3,20}$")

MAX_JOBS = 30
MAX_LOG_LINES = 300

SOURCES_SQL = """
SELECT s.code, s.name, s.source_type, s.base_currency,
       (SELECT COUNT(*) FROM exchange_rates r WHERE r.source_id = s.id) AS rates,
       (SELECT MIN(rate_date) FROM exchange_rates r WHERE r.source_id = s.id) AS min_date,
       (SELECT MAX(rate_date) FROM exchange_rates r WHERE r.source_id = s.id) AS max_date
FROM sources s
ORDER BY s.code
"""

FETCH_SQL = """
SELECT f.id, s.code AS source_code, f.started_at, f.finished_at, f.status,
       f.records_saved, f.from_cache, f.error_message
FROM fetch_logs f
JOIN sources s ON s.id = f.source_id
ORDER BY f.id DESC
LIMIT 10
"""

ALERTS_SQL = """
SELECT a.id, s.code AS source_code, c.code AS currency_code, a.rate_date,
       a.rate, a.z_score, a.message, a.sent_to_telegram, a.created_at
FROM alerts a
JOIN sources s ON s.id = a.source_id
JOIN currencies c ON c.id = a.currency_id
ORDER BY a.id DESC
LIMIT 10
"""


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def resolve_python() -> str:
    """Python из виртуального окружения проекта, если он есть."""
    for candidate in (ROOT / ".venv" / "bin" / "python", ROOT / ".venv" / "Scripts" / "python.exe"):
        if candidate.exists():
            return str(candidate)
    return sys.executable


PYTHON = resolve_python()


def cli_env() -> dict[str, str]:
    env = os.environ.copy()
    env.pop("VIRTUAL_ENV", None)
    env["PYTHONUNBUFFERED"] = "1"
    src = str(ROOT / "src")
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join([p for p in (src, existing) if p])
    return env


def cli_base() -> list[str]:
    return [PYTHON, "-m", "currency_monitor"]


# --------------------------------------------------------------------------- #
# Классификация ошибок выполнения (для показа на панели)
# --------------------------------------------------------------------------- #

_ERROR_KEYWORDS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    (
        "telegram",
        "Ошибка отправки в Telegram",
        "Проверьте TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID в блоке Telegram и доступ к api.telegram.org.",
        ("telegram",),
    ),
    (
        "timeout",
        "Таймаут: источник не ответил вовремя",
        "Источник медленный или недоступен. Проверьте интернет, повторите загрузку "
        "или увеличьте http.timeout_seconds в config.yaml.",
        ("таймаут", "timed out", "timeout"),
    ),
    (
        "network",
        "Нет соединения с источником (сеть недоступна)",
        "Проверьте интернет / VPN / прокси и повторите загрузку. "
        "Кнопка «Проверить связь» покажет доступность источников.",
        (
            "сбой сети", "connection", "name or service", "name resolution", "unreachable",
            "no route to host", "max retries exceeded", "failed to establish",
        ),
    ),
    (
        "format",
        "Неожиданный формат ответа источника",
        "Источник вернул не тот JSON/HTML/XML, который ожидался: изменился формат "
        "или ответ подменён прокси/капчей.",
        (
            "unexpectedformat", "parseerror", "некорректный json", "некорректный xml",
            "не найдена таблица", "неожиданном формате", "отсутствует", "не удалось извлечь",
        ),
    ),
    (
        "validation",
        "Команда отклонена проверкой параметров",
        "Проверьте параметры в форме слева — панель передаёт их в CLI без изменений.",
        ("invalid value", "неизвестное действие", "недопустим", "error:"),
    ),
)


def classify_error(lines: list[str]) -> dict | None:
    """Определить тип ошибки по выводу CLI и вернуть человекочитаемое описание."""
    error_lines: list[str] = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("$") or line.startswith("###"):
            continue
        if ("[ERROR]" in line or "Error:" in line or "| ERROR" in line
                or "Traceback" in line or "Попытка" in line):
            error_lines.append(line)
    if not error_lines:
        return None
    text = "\n".join(error_lines).lower()
    for kind, title, hint, keywords in _ERROR_KEYWORDS:
        if any(keyword in text for keyword in keywords):
            return {"kind": kind, "title": title, "hint": hint, "details": error_lines[-8:]}
    return {
        "kind": "unknown",
        "title": "Команда завершилась с ошибкой",
        "hint": "Подробности — в консоли выполнения ниже.",
        "details": error_lines[-8:],
    }


# --------------------------------------------------------------------------- #
# Фоновые задачи (запуск CLI-команд)
# --------------------------------------------------------------------------- #


@dataclass
class Job:
    id: int
    title: str
    steps: list[tuple[str, list[str], dict[str, str] | None]]
    status: str = "queued"  # queued | running | success | failed | cancelled
    started_at: str | None = None
    finished_at: str | None = None
    returncode: int | None = None
    lines: list[str] = field(default_factory=list)
    proc: subprocess.Popen[str] | None = None
    cancel_requested: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def add_line(self, text: str) -> None:
        with self.lock:
            self.lines.append(text)

    def snapshot(self, with_lines: bool = True) -> dict:
        with self.lock:
            error = classify_error(self.lines) if self.status == "failed" else None
            data: dict = {
                "id": self.id,
                "title": self.title,
                "status": self.status,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "returncode": self.returncode,
                "lines_count": len(self.lines),
                "error": error,
            }
            if with_lines:
                data["lines"] = list(self.lines)
            return data


def _normalize_steps(
    steps: list[tuple],
) -> list[tuple[str, list[str], dict[str, str] | None]]:
    """Привести шаги к формату (название, команда, доп. env)."""
    normalized: list[tuple[str, list[str], dict[str, str] | None]] = []
    for step in steps:
        title = str(step[0])
        cmd = list(step[1])
        extra_env = dict(step[2]) if len(step) > 2 and step[2] else None
        normalized.append((title, cmd, extra_env))
    return normalized


_JOBS: dict[int, Job] = {}
_JOBS_ORDER: list[int] = []
_JOBS_LOCK = threading.Lock()
_JOB_SEQ = 1


def register_job(title: str, steps: list[tuple]) -> Job:
    global _JOB_SEQ
    with _JOBS_LOCK:
        job = Job(id=_JOB_SEQ, title=title, steps=_normalize_steps(steps))
        _JOB_SEQ += 1
        _JOBS[job.id] = job
        _JOBS_ORDER.append(job.id)
        while len(_JOBS_ORDER) > MAX_JOBS:
            _JOBS.pop(_JOBS_ORDER.pop(0), None)
        return job


def get_job(job_id: int) -> Job | None:
    with _JOBS_LOCK:
        return _JOBS.get(job_id)


def active_job() -> Job | None:
    with _JOBS_LOCK:
        jobs = [_JOBS[jid] for jid in _JOBS_ORDER if jid in _JOBS]
    for job in reversed(jobs):
        if job.status in ("queued", "running"):
            return job
    return None


def list_jobs() -> list[dict]:
    with _JOBS_LOCK:
        jobs = [_JOBS[jid] for jid in reversed(_JOBS_ORDER) if jid in _JOBS]
    return [job.snapshot(with_lines=False) for job in jobs]


def execute_job(job: Job) -> None:
    job.add_line(f"### {job.title} ({now_str()})")
    failed: int = 0
    try:
        for title, cmd, extra_env in job.steps:
            if job.cancel_requested:
                break
            job.add_line(f"$ {' '.join(cmd)}")
            if extra_env:
                job.add_line("  (переопределения env: " + ", ".join(f"{k}={v}" for k, v in extra_env.items()) + ")")
            env = cli_env()
            if extra_env:
                env.update(extra_env)
            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(ROOT),
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
            except OSError as exc:
                job.add_line(f"[ERROR] не удалось запустить команду: {exc}")
                failed = 127
                break
            job.proc = proc
            assert proc.stdout is not None
            for line in proc.stdout:
                job.add_line(line.rstrip("\n"))
            proc.stdout.close()
            rc = proc.wait()
            job.proc = None
            job.add_line(f"[шаг «{title}» завершён с кодом {rc}]")
            if rc != 0:
                failed = rc
    except Exception as exc:  # pragma: no cover - защита от неожиданных ошибок
        job.add_line(f"[ERROR] сбой выполнения задачи: {exc}")
        failed = failed or 1
    finally:
        job.returncode = failed
        job.finished_at = now_str()
        if job.cancel_requested:
            job.status = "cancelled"
        else:
            job.status = "success" if failed == 0 else "failed"
        job.add_line(f"### Завершено: статус={job.status}, код={failed} ({job.finished_at})")


def start_job(title: str, steps: list[tuple]) -> Job:
    job = register_job(title, steps)
    job.status = "running"
    job.started_at = now_str()
    thread = threading.Thread(target=execute_job, args=(job,), daemon=True, name=f"job-{job.id}")
    thread.start()
    return job


def cancel_job(job: Job) -> bool:
    job.cancel_requested = True
    proc = job.proc
    if proc and proc.poll() is None:
        try:
            proc.terminate()
        except OSError:
            return False
        return True
    return False


# --------------------------------------------------------------------------- #
# Валидация параметров (whitelist команд CLI)
# --------------------------------------------------------------------------- #


def _source_param(params: dict, allowed: tuple[str, ...], *, allow_empty: bool = False,
                  default: str | None = None) -> str | None:
    value = str(params.get("source") or "").strip().lower()
    if not value:
        if allow_empty:
            return default
        raise ValueError("Не указан источник данных.")
    if value not in allowed:
        raise ValueError(f"Недопустимый источник: {value!r}. Доступны: {', '.join(allowed)}")
    return value


def _int_param(params: dict, name: str, *, low: int, high: int, label: str,
               default: int | None = None) -> int | None:
    raw = params.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = int(str(raw).strip())
    except ValueError as exc:
        raise ValueError(f"{label}: ожидается целое число, получено {raw!r}") from exc
    if not (low <= value <= high):
        raise ValueError(f"{label}: допустимый диапазон {low}..{high}")
    return value


def _date_param(params: dict, name: str, label: str) -> str | None:
    raw = params.get(name)
    if raw is None or str(raw).strip() == "":
        return None
    value = str(raw).strip()
    if not DATE_RE.match(value):
        raise ValueError(f"{label}: ожидается дата в формате YYYY-MM-DD")
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"{label}: некорректная дата {value!r}") from exc
    return value


def _bool_param(params: dict, name: str) -> bool:
    return bool(params.get(name))


def _code_param(params: dict, name: str, label: str, *, required: bool = False) -> str:
    value = str(params.get(name) or "").strip().upper()
    if not value:
        if required:
            raise ValueError(f"{label}: значение обязательно.")
        return ""
    if not CODE_RE.match(value):
        raise ValueError(f"{label}: код из 2–12 латинских букв или цифр (например, USD).")
    return value


def _currencies_param(params: dict) -> list[str]:
    raw = str(params.get("currencies") or "")
    codes: list[str] = []
    for chunk in re.split(r"[,\s;]+", raw):
        code = chunk.strip().upper()
        if not code:
            continue
        if not CODE_RE.match(code):
            raise ValueError(f"Список валют: некорректный код {code!r}.")
        if code not in codes:
            codes.append(code)
    if len(codes) > 20:
        raise ValueError("Список валют: не более 20 кодов за один запрос.")
    return codes


def build_steps(action: str, params: dict) -> tuple[str, list[tuple[str, list[str]]]]:
    """Превратить действие панели в список CLI-команд (жёсткий whitelist)."""
    base = cli_base()
    action = (action or "").strip()

    if action == "init-db":
        return "Инициализация БД", [("init-db", base + ["init-db"])]

    if action == "list-currencies":
        return "Список валют", [("list-currencies", base + ["list-currencies"])]

    if action == "add-currency":
        code = _code_param(params, "code", "Код валюты", required=True)
        name = str(params.get("name") or "").strip()
        if not name:
            raise ValueError("Укажите название валюты.")
        cmd = base + ["add-currency", code, "--name", name]
        symbol = str(params.get("symbol") or "").strip()
        notes = str(params.get("notes") or "").strip()
        if symbol:
            cmd += ["--symbol", symbol]
        if notes:
            cmd += ["--notes", notes]
        return f"Добавление валюты {code}", [(f"add-currency {code}", cmd)]

    if action == "fetch":
        source = _source_param(params, FETCH_SOURCES, default="all") or "all"
        days = _int_param(params, "days", low=1, high=3650, label="Глубина (дней)")
        start = _date_param(params, "start_date", "Дата начала")
        end = _date_param(params, "end_date", "Дата окончания")
        if start and end and start > end:
            raise ValueError("Дата начала не может быть позже даты окончания.")
        cmd = base + ["fetch", "--source", source]
        if days is not None:
            cmd += ["--days", str(days)]
        if start:
            cmd += ["--start-date", start]
        if end:
            cmd += ["--end-date", end]
        if _bool_param(params, "no_cache"):
            cmd += ["--no-cache"]
        return f"Загрузка данных ({source})", [("fetch", cmd)]

    if action == "analyze":
        source = _source_param(params, DATA_SOURCES, allow_empty=True)
        currencies = _currencies_param(params)
        cmd = base + ["analyze"]
        if source:
            cmd += ["--source", source]
        if currencies:
            cmd += ["--currencies", ",".join(currencies)]
        return "Аналитика", [("analyze", cmd)]

    if action == "plot":
        source = _source_param(params, DATA_SOURCES, allow_empty=True)
        focus = _code_param(params, "focus", "Валюта фокуса")
        cmd = base + ["plot"]
        if source:
            cmd += ["--source", source]
        if focus:
            cmd += ["--focus", focus]
        return "Графики", [("plot", cmd)]

    if action == "export":
        fmt = str(params.get("fmt") or "json").strip().lower()
        if fmt not in ("json", "csv"):
            raise ValueError("Формат экспорта: json или csv.")
        source = _source_param(params, DATA_SOURCES, allow_empty=True)
        filename = "report.json" if fmt == "json" else "rates.csv"
        cmd = base + ["export", "--format", fmt, "--output", f"output/{filename}"]
        if source:
            cmd += ["--source", source]
        return f"Экспорт {fmt.upper()}", [(f"export-{fmt}", cmd)]

    if action == "notify":
        source = _source_param(params, DATA_SOURCES, allow_empty=True)
        dry = _bool_param(params, "dry_run")
        cmd = base + ["notify"]
        if source:
            cmd += ["--source", source]
        if dry:
            cmd += ["--dry-run"]
        return ("Telegram: превью" if dry else "Telegram: отправка"), [("notify", cmd)]

    if action == "schedule-once":
        source = _source_param(params, FETCH_SOURCES, default="all") or "all"
        days = _int_param(params, "days", low=1, high=3650, label="Глубина (дней)", default=30) or 30
        cmd = base + ["schedule", "--source", source, "--run-once", "--days", str(days)]
        if _bool_param(params, "dry_run_notify"):
            cmd += ["--dry-run-notify"]
        return "Плановый цикл (однократно)", [("schedule", cmd)]

    if action == "pipeline":
        source = _source_param(params, FETCH_SOURCES, default="all") or "all"
        days = _int_param(params, "days", low=1, high=3650, label="Глубина (дней)", default=30) or 30
        focus = _code_param(params, "focus", "Валюта фокуса")
        analyze_source = source if source != "all" else "frankfurter"
        plot_cmd = base + ["plot", "--source", analyze_source]
        if focus:
            plot_cmd += ["--focus", focus]
        steps = [
            ("init-db", base + ["init-db"]),
            ("fetch", base + ["fetch", "--source", source, "--days", str(days)]),
            ("analyze", base + ["analyze", "--source", analyze_source]),
            ("plot", plot_cmd),
            ("export-json", base + ["export", "--format", "json", "--source", analyze_source,
                                    "--output", "output/report.json"]),
            ("export-csv", base + ["export", "--format", "csv", "--source", analyze_source,
                                   "--output", "output/rates.csv"]),
            ("notify-dry", base + ["notify", "--source", analyze_source, "--dry-run"]),
        ]
        return "Полный цикл", steps

    if action == "demo-unknown-source":
        return "Демо ошибки: неизвестный источник", [
            ("fetch unknown_src", base + ["fetch", "--source", "unknown_src"]),
        ]

    if action == "demo-bad-export":
        return "Демо ошибки: неверный формат экспорта", [
            ("export xml", base + ["export", "--format", "xml", "--source", "frankfurter",
                                   "--output", "output/report.xml"]),
        ]

    if action == "demo-bad-telegram":
        env = {
            "TELEGRAM_ENABLED": "true",
            "TELEGRAM_BOT_TOKEN": "000000000:INVALID_TOKEN_DEMO",
            "TELEGRAM_CHAT_ID": "123456",
        }
        return "Демо ошибки: неверный токен Telegram", [
            ("notify", base + ["notify", "--source", "frankfurter"], env),
        ]

    if action == "demo-offline":
        env = {
            "CURRENCY_MONITOR_FRANKFURTER_URL": "http://127.0.0.1:9",
            "CURRENCY_MONITOR_CACHE_ENABLED": "false",
            "CURRENCY_MONITOR_HTTP_TIMEOUT": "3",
            "CURRENCY_MONITOR_HTTP_RETRIES": "1",
        }
        return "Демо ошибки: нет сети (хост недоступен)", [
            ("fetch frankfurter", base + ["fetch", "--source", "frankfurter", "--days", "1", "--no-cache"], env),
        ]

    if action == "demo-timeout":
        env = {
            "CURRENCY_MONITOR_FRANKFURTER_URL": "http://192.0.2.1:81",
            "CURRENCY_MONITOR_CACHE_ENABLED": "false",
            "CURRENCY_MONITOR_HTTP_TIMEOUT": "1.5",
            "CURRENCY_MONITOR_HTTP_RETRIES": "1",
            "CURRENCY_MONITOR_HTTP_BACKOFF": "0.1",
        }
        return "Демо ошибки: таймаут источника", [
            ("fetch frankfurter", base + ["fetch", "--source", "frankfurter", "--days", "1", "--no-cache"], env),
        ]

    if action in ("demo-format", "demo-bad-format"):
        env = {
            "CURRENCY_MONITOR_FRANKFURTER_URL": f"http://127.0.0.1:{PANEL_PORT}/demo/bad-frankfurter",
            "CURRENCY_MONITOR_CACHE_ENABLED": "false",
            "CURRENCY_MONITOR_HTTP_TIMEOUT": "5",
            "CURRENCY_MONITOR_HTTP_RETRIES": "1",
        }
        return "Демо ошибки: неожиданный формат ответа", [
            ("fetch frankfurter", base + ["fetch", "--source", "frankfurter", "--days", "1", "--no-cache"], env),
        ]

    raise ValueError(f"Неизвестное действие: {action!r}")


# --------------------------------------------------------------------------- #
# Чтение состояния проекта: БД, отчёт, графики, лог, .env
# --------------------------------------------------------------------------- #


def _file_info(path: Path) -> dict:
    if not path.exists():
        return {"exists": False, "name": path.name, "size": 0, "mtime": None}
    stat = path.stat()
    return {
        "exists": True,
        "name": path.name,
        "size": stat.st_size,
        "mtime": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
    }


def list_charts() -> list[dict]:
    if not CHARTS_DIR.exists():
        return []
    charts: list[dict] = []
    for path in sorted(CHARTS_DIR.glob("*.png")):
        stat = path.stat()
        mtime_ms = int(stat.st_mtime * 1000)
        charts.append({
            "name": path.name,
            "size": stat.st_size,
            "mtime": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            "url": f"/chart/{path.name}?t={mtime_ms}",
        })
    return charts


def read_report() -> dict | None:
    report_path = OUTPUT_DIR / "report.json"
    if not report_path.exists():
        return None
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"error": f"Не удалось прочитать report.json: {exc}"}
    data["_meta"] = _file_info(report_path)
    return data


def tail_log(lines: int = 200) -> str:
    limit = max(10, min(lines, MAX_LOG_LINES))
    if not LOG_PATH.exists():
        return ""
    try:
        raw = LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return f"Не удалось прочитать лог: {exc}"
    return "\n".join(raw[-limit:])


def build_outputs_info() -> dict:
    return {
        "report": _file_info(OUTPUT_DIR / "report.json"),
        "csv": _file_info(OUTPUT_DIR / "rates.csv"),
        "charts": list_charts(),
    }


def build_status() -> dict:
    status: dict = {
        "project_root": str(ROOT),
        "python": PYTHON,
        "db": {
            "path": str(DB_PATH),
            "exists": DB_PATH.exists(),
            "size_bytes": DB_PATH.stat().st_size if DB_PATH.exists() else 0,
        },
        "counts": {},
        "sources": [],
        "migrations": [],
        "currencies": [],
        "alerts": [],
        "last_fetch": [],
        "outputs": build_outputs_info(),
        "active_job": None,
        "server_time": now_str(),
    }
    running = active_job()
    if running:
        status["active_job"] = running.snapshot(with_lines=False)
    if not DB_PATH.exists():
        return status
    try:
        con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=3)
        con.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        status["db"]["error"] = str(exc)
        return status
    try:
        for table in ("currencies", "exchange_rates", "fetch_logs", "alerts", "sources", "schema_migrations"):
            try:
                status["counts"][table] = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except sqlite3.Error:
                status["counts"][table] = None
        status["sources"] = [dict(row) for row in con.execute(SOURCES_SQL)]
        status["migrations"] = [dict(row) for row in con.execute(
            "SELECT version, filename, applied_at FROM schema_migrations ORDER BY version"
        )]
        status["currencies"] = [dict(row) for row in con.execute(
            "SELECT code, name, symbol, is_active, notes FROM currencies ORDER BY code"
        )]
        status["alerts"] = [dict(row) for row in con.execute(ALERTS_SQL)]
        status["last_fetch"] = [dict(row) for row in con.execute(FETCH_SQL)]
    except sqlite3.Error as exc:
        status["db"]["error"] = str(exc)
    finally:
        con.close()
    return status


def read_env_file() -> dict[str, str]:
    values: dict[str, str] = {}
    if not ENV_PATH.exists():
        return values
    for raw in ENV_PATH.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def write_env_values(updates: dict[str, str]) -> None:
    if ENV_PATH.exists():
        lines = ENV_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
    else:
        lines = ["# Настройки окружения (создано веб-панелью)"]
    remaining = dict(updates)
    for index, raw in enumerate(lines):
        stripped = raw.strip()
        if stripped.startswith("#") or "=" not in stripped:
            continue
        key = stripped.split("=", 1)[0].strip()
        if key in remaining:
            lines[index] = f'{key}="{remaining.pop(key)}"'
    for key, value in remaining.items():
        lines.append(f'{key}="{value}"')
    ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def telegram_settings() -> dict:
    env = read_env_file()
    token = env.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = env.get("TELEGRAM_CHAT_ID", "")
    enabled = env.get("TELEGRAM_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")
    return {
        "enabled": enabled,
        "has_token": bool(token),
        "token_hint": ("…" + token[-4:]) if token else "",
        "chat_id": chat_id,
    }


def update_telegram_settings(params: dict) -> dict:
    enabled = bool(params.get("enabled"))
    token = str(params.get("bot_token") or "").strip()
    chat_id = str(params.get("chat_id") or "").strip()
    updates: dict[str, str] = {"TELEGRAM_ENABLED": "true" if enabled else "false"}
    if token:
        if not TOKEN_RE.match(token):
            raise ValueError("Токен бота не похож на токен Telegram (ожидается формат 123456:ABC...).")
        updates["TELEGRAM_BOT_TOKEN"] = token
    if chat_id:
        if not CHAT_RE.match(chat_id):
            raise ValueError("Chat ID должен состоять из цифр (возможен ведущий минус).")
        updates["TELEGRAM_CHAT_ID"] = chat_id
    write_env_values(updates)
    return telegram_settings()


# --------------------------------------------------------------------------- #
# Проверка доступности источников (для отображения на панели)
# --------------------------------------------------------------------------- #


def _source_urls() -> dict[str, str]:
    """URL источников из config.yaml (простое чтение, без PyYAML)."""
    urls = {
        "frankfurter": "https://api.frankfurter.dev/v1",
        "cbr_html": "https://www.cbr.ru/currency_base/daily/",
        "telegram": "https://api.telegram.org",
    }
    if CONFIG_PATH.exists():
        text = CONFIG_PATH.read_text(encoding="utf-8", errors="replace")
        for name, pattern in (
            ("frankfurter", r"base_url:\s*\"?([^\"\s]+)"),
            ("cbr_html", r"html_url:\s*\"?([^\"\s]+)"),
            ("telegram", r"api_base_url:\s*\"?([^\"\s]+)"),
        ):
            match = re.search(pattern, text)
            if match:
                urls[name] = match.group(1).strip()
    return urls


def _check_url(name: str, url: str, timeout: float = 5.0) -> dict:
    started = time.monotonic()
    result: dict = {
        "name": name,
        "url": url,
        "ok": False,
        "reachable": False,
        "status": None,
        "error": None,
        "elapsed_ms": 0,
    }
    request = urllib.request.Request(url, method="GET", headers={"User-Agent": "CurrencyMonitorPanel/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result["status"] = int(response.status)
            response.read(512)
            result["reachable"] = True
            result["ok"] = True
    except urllib.error.HTTPError as exc:
        # Хост ответил — значит он доступен, просто статус не 2xx/3xx
        result["status"] = int(exc.code)
        result["reachable"] = True
        result["ok"] = 200 <= int(exc.code) < 400
        result["error"] = f"HTTP {exc.code}"
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
            result["error"] = f"Таймаут ({timeout:g} с)"
        else:
            result["error"] = f"Нет соединения: {reason}"
    except TimeoutError:
        result["error"] = f"Таймаут ({timeout:g} с)"
    except Exception as exc:  # pragma: no cover - защита от неожиданных ошибок
        result["error"] = str(exc)
    result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    return result


def netcheck(timeout: float = 5.0) -> dict:
    """Параллельно проверить доступность источников данных и Telegram."""
    targets = list(_source_urls().items())
    results: list[dict] = [
        {"name": name, "url": url, "ok": False, "reachable": False,
         "status": None, "error": "нет ответа", "elapsed_ms": 0}
        for name, url in targets
    ]

    def worker(index: int, name: str, url: str) -> None:
        results[index] = _check_url(name, url, timeout)

    threads = [
        threading.Thread(target=worker, args=(i, name, url), daemon=True, name=f"netcheck-{name}")
        for i, (name, url) in enumerate(targets)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout + 2.0)
    return {
        "checked_at": now_str(),
        "internet": any(bool(item.get("reachable")) for item in results),
        "results": results,
    }


# --------------------------------------------------------------------------- #
# HTML/CSS/JS интерфейс (без внешних CDN)
# --------------------------------------------------------------------------- #

HTML_HEAD = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Currency Monitor — панель управления</title>
<style>
:root{
  --bg:#0f1419; --card:#161d26; --card2:#1d2733; --border:#2b3845;
  --text:#e6edf3; --muted:#8b98a5; --accent:#4da3ff;
  --ok:#3fb950; --warn:#d29922; --err:#f85149;
}
*{box-sizing:border-box;}
body{margin:0;background:var(--bg);color:var(--text);
  font:14px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;}
header{position:sticky;top:0;z-index:10;display:flex;flex-wrap:wrap;gap:10px;align-items:center;
  padding:12px 18px;background:#0d1117ee;backdrop-filter:blur(6px);
  border-bottom:1px solid var(--border);}
header h1{margin:0;font-size:18px;font-weight:650;letter-spacing:.2px;}
header h1 span{color:var(--accent);}
.badges{display:flex;flex-wrap:wrap;gap:6px;margin-left:auto;}
.badge{background:var(--card2);border:1px solid var(--border);border-radius:999px;
  padding:3px 10px;font-size:12px;color:var(--muted);white-space:nowrap;}
.badge b{color:var(--text);font-weight:600;}
.badge.ok b{color:var(--ok);}
.badge.err b{color:var(--err);}
main{display:grid;grid-template-columns:minmax(340px,430px) minmax(0,1fr);
  gap:14px;padding:14px 18px 40px;align-items:start;}
@media (max-width:1000px){main{grid-template-columns:1fr;}}
.col{display:flex;flex-direction:column;gap:14px;min-width:0;}
.card{background:var(--card);border:1px solid var(--border);border-radius:10px;padding:14px;}
.card h2{margin:0 0 10px;font-size:13px;text-transform:uppercase;letter-spacing:.6px;color:var(--muted);}
label{display:block;font-size:12px;color:var(--muted);margin:8px 0 3px;}
input,select,textarea,button{font:inherit;}
input,select{width:100%;background:var(--card2);border:1px solid var(--border);
  border-radius:6px;color:var(--text);padding:6px 8px;}
input[type=checkbox]{width:auto;margin-right:6px;vertical-align:-1px;}
button{background:var(--card2);border:1px solid var(--border);color:var(--text);
  border-radius:6px;padding:7px 12px;cursor:pointer;transition:.15s;}
button:hover{border-color:var(--accent);color:#fff;}
button.primary{background:#1f6feb;border-color:#1f6feb;color:#fff;}
button.primary:hover{background:#2b7ef5;}
button:disabled{opacity:.5;cursor:not-allowed;}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:flex-end;}
.row>.grow{flex:1 1 110px;min-width:0;}
.inline{display:flex;align-items:center;gap:6px;margin-top:8px;font-size:12px;color:var(--muted);}
pre{margin:0;background:#0b0f14;border:1px solid var(--border);border-radius:8px;
  padding:10px;overflow:auto;font:12px/1.5 ui-monospace,SFMono-Regular,Consolas,monospace;
  white-space:pre-wrap;word-break:break-word;}
#console{height:320px;}
#log{max-height:260px;}
.scroll{overflow-x:auto;}
table{width:100%;border-collapse:collapse;font-size:12.5px;}
th,td{padding:5px 7px;border-bottom:1px solid var(--border);text-align:left;vertical-align:top;}
th{color:var(--muted);font-weight:600;font-size:11.5px;text-transform:uppercase;letter-spacing:.4px;}
td.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap;}
.pos{color:var(--ok);} .neg{color:var(--err);}
.charts{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:10px;}
.chart{background:var(--card2);border:1px solid var(--border);border-radius:8px;padding:6px;text-align:center;}
.chart img{width:100%;height:170px;object-fit:contain;background:#fff;border-radius:5px;cursor:zoom-in;}
.chart .meta{font-size:11px;color:var(--muted);margin-top:4px;word-break:break-all;}
.state{padding:2px 8px;border-radius:999px;font-size:11px;margin-left:6px;font-weight:600;}
.state.success{background:#12351f;color:var(--ok);}
.state.failed{background:#3a1517;color:var(--err);}
.state.running{background:#1b2b40;color:var(--accent);}
.state.cancelled{background:#33290f;color:var(--warn);}
.toast{position:fixed;right:16px;bottom:16px;background:#3a1517;border:1px solid var(--err);
  color:#ffd7d5;padding:10px 14px;border-radius:8px;max-width:440px;z-index:99;display:none;}
.toast.ok{background:#12351f;border-color:var(--ok);color:#d5ffdf;}
.muted{color:var(--muted);font-size:12px;}
h3{margin:14px 0 6px;font-size:13px;color:var(--text);font-weight:600;}
h3:first-child{margin-top:0;}
[hidden]{display:none!important;}
.alert{margin-bottom:10px;padding:10px 12px;border-radius:8px;border:1px solid var(--err);
  background:#2a1114;color:#ffd7d5;font-size:13px;}
.alert b{display:block;font-size:13.5px;margin-bottom:3px;color:#ff9c94;}
.alert .hint{color:#ffb3ac;font-size:12px;line-height:1.4;}
.alert pre{margin-top:8px;background:#1b0d0f;border-color:#5a2127;color:#ffd7d5;max-height:130px;}
.alert.network b{color:#ffb86c;}
.alert .kind{float:right;font-size:11px;color:#ff9c94;opacity:.85;}
.ok-row{display:flex;gap:8px;align-items:center;padding:4px 0;font-size:12.5px;border-bottom:1px solid var(--border);}
.ok-row:last-child{border-bottom:none;}
.dot{width:9px;height:9px;border-radius:50%;flex:none;}
.dot.green{background:var(--ok);} .dot.yellow{background:var(--warn);} .dot.red{background:var(--err);}
.ok-row .name{font-weight:600;min-width:96px;}
.ok-row .meta{color:var(--muted);font-size:11.5px;margin-left:auto;text-align:right;}
</style>
</head>
"""

SOURCE_OPTIONS = """<option value="frankfurter">frankfurter (API ЕЦБ)</option>
<option value="cbr_html">cbr_html (ЦБ РФ, HTML)</option>
<option value="cbr_xml">cbr_xml (ЦБ РФ, XML)</option>"""

HTML_BODY = """<body>
<header>
  <h1>Currency&nbsp;Monitor <span>· панель</span></h1>
  <div class="badges" id="badges"></div>
  <button id="refresh_all" title="Перечитать состояние проекта">⟳ Обновить</button>
</header>
<main>
 <div class="col">

  <section class="card">
    <h2>Управление</h2>
    <div class="row">
      <button class="primary" data-action="init-db">init-db</button>
      <button data-action="list-currencies">list-currencies</button>
    </div>
    <h3>Полный цикл</h3>
    <p class="muted" style="margin:0 0 6px">init-db → fetch → analyze → plot → export JSON/CSV → notify dry-run</p>
    <div class="row">
      <div class="grow"><label>Источник</label>
        <select id="pipe_source"><option value="all">all (оба)</option>""" + SOURCE_OPTIONS + """</select></div>
      <div class="grow"><label>Дней</label><input id="pipe_days" type="number" value="30" min="1" max="3650"></div>
      <div class="grow"><label>Фокус</label><input id="pipe_focus" maxlength="12" value="USD"></div>
    </div>
    <div style="margin-top:8px"><button class="primary" id="run_pipeline">Запустить полный цикл</button></div>
  </section>

  <section class="card">
    <h2>Сбор данных</h2>
    <div class="row">
      <div class="grow"><label>Источник</label>
        <select id="fetch_source"><option value="all">all (оба)</option>""" + SOURCE_OPTIONS + """</select></div>
      <div class="grow"><label>Дней</label><input id="fetch_days" type="number" min="1" max="3650" placeholder="по умолчанию"></div>
    </div>
    <div class="row">
      <div class="grow"><label>С даты</label><input id="fetch_start" type="date"></div>
      <div class="grow"><label>По дату</label><input id="fetch_end" type="date"></div>
    </div>
    <div class="inline"><label style="margin:0"><input type="checkbox" id="fetch_nocache"> без кэша (--no-cache)</label></div>
    <div style="margin-top:8px"><button class="primary" id="run_fetch">Загрузить курсы</button></div>
  </section>

  <section class="card">
    <h2>Аналитика и графики</h2>
    <div class="row">
      <div class="grow"><label>Источник</label>
        <select id="ana_source"><option value="">(авто)</option>""" + SOURCE_OPTIONS + """</select></div>
      <div class="grow"><label>Фокус (валюта)</label><input id="ana_focus" maxlength="12" placeholder="USD"></div>
    </div>
    <label>Валюты через запятую (пусто = из config.yaml)</label>
    <input id="ana_currencies" placeholder="USD,EUR,GBP,CNY,JPY,CHF">
    <div class="row" style="margin-top:8px">
      <button id="run_analyze">Анализ</button>
      <button id="run_plot">Построить графики</button>
    </div>
  </section>

  <section class="card">
    <h2>Экспорт</h2>
    <div class="row">
      <div class="grow"><label>Источник</label>
        <select id="exp_source"><option value="">(авто)</option>""" + SOURCE_OPTIONS + """</select></div>
      <button id="run_export_json">JSON</button>
      <button id="run_export_csv">CSV</button>
    </div>
    <div class="inline" id="export_info"></div>
  </section>

  <section class="card">
    <h2>Telegram</h2>
    <div class="row">
      <div class="grow"><label>Источник сводки</label>
        <select id="tg_source"><option value="">(авто)</option>""" + SOURCE_OPTIONS + """</select></div>
    </div>
    <div class="inline"><span>«Превью» — dry-run без отправки; «Отправить» — реальная отправка в Telegram.</span></div>
    <div class="row" style="margin-top:8px">
      <button id="run_notify_dry">Превью сводки</button>
      <button class="primary" id="run_notify">Отправить</button>
    </div>
    <h3>Настройки (.env)</h3>
    <div class="inline"><label style="margin:0"><input type="checkbox" id="tg_enabled"> уведомления включены</label></div>
    <label>Токен бота (пусто = не менять)</label>
    <input id="tg_token" placeholder="123456789:AA..." autocomplete="off">
    <label>Chat ID</label>
    <input id="tg_chat" placeholder="-100123456789">
    <div class="row" style="margin-top:8px">
      <button id="save_tg">Сохранить</button>
      <span class="muted" id="tg_hint"></span>
    </div>
  </section>

  <section class="card">
    <h2>Планировщик (один цикл)</h2>
    <div class="row">
      <div class="grow"><label>Источник</label>
        <select id="sch_source"><option value="all">all (оба)</option>""" + SOURCE_OPTIONS + """</select></div>
      <div class="grow"><label>Дней</label><input id="sch_days" type="number" value="30" min="1" max="3650"></div>
    </div>
    <div class="inline"><label style="margin:0"><input type="checkbox" id="sch_dry" checked> dry-run уведомления</label></div>
    <div style="margin-top:8px"><button id="run_schedule">Выполнить цикл</button></div>
    <p class="muted" style="margin:10px 0 0">Непрерывный планировщик запускается в терминале:<br>
      <code>python -m currency_monitor schedule --source all --daily-time 09:30</code></p>
  </section>

  <section class="card">
    <h2>Проверка обработки ошибок</h2>
    <p class="muted" style="margin:0 0 8px">Каждая кнопка запускает реальный сбойный сценарий — ошибка
      появится в красном блоке «Выполнение» с пояснением и деталями.</p>
    <div class="row">
      <button id="demo_offline" title="Недоступный хост 127.0.0.1:9">Нет сети</button>
      <button id="demo_timeout" title="Неотвечающий хост 192.0.2.1">Таймаут</button>
      <button id="demo_format" title="Источник вернёт HTML вместо JSON">Неожиданный формат</button>
    </div>
    <div class="row" style="margin-top:8px">
      <button id="demo_unknown_source">Неизвестный источник</button>
      <button id="demo_bad_export">Неверный формат экспорта</button>
      <button id="demo_bad_telegram">Неверный токен Telegram</button>
    </div>
  </section>

 </div>
"""

HTML_BODY += """
 <div class="col">

  <section class="card">
    <h2>Выполнение <span id="job_state"></span></h2>
    <div id="alert" class="alert" hidden></div>
    <pre id="console">Пока ничего не запускалось.</pre>
    <div class="row" style="margin-top:8px">
      <button id="cancel_job" hidden>Остановить</button>
      <button id="clear_console">Очистить консоль</button>
    </div>
  </section>

  <section class="card">
    <h2>Связь с источниками</h2>
    <div class="row">
      <button id="run_netcheck">Проверить связь</button>
      <span class="muted" id="netcheck_meta"></span>
    </div>
    <div id="netcheck" class="scroll" style="margin-top:8px"><span class="muted">Проверка не выполнялась.</span></div>
  </section>

  <section class="card">
    <h2>Графики</h2>
    <div id="charts" class="charts"><span class="muted">Графиков пока нет — нажмите «Построить графики».</span></div>
  </section>

  <section class="card">
    <h2>Отчёт</h2>
    <div id="report" class="scroll"><span class="muted">Отчёт ещё не сформирован.</span></div>
  </section>

  <section class="card">
    <h2>Валюты и источники</h2>
    <div id="currencies" class="scroll"><span class="muted">Нет данных.</span></div>
    <h3>Добавить валюту</h3>
    <div class="row">
      <div class="grow"><label>Код</label><input id="cur_code" maxlength="12" placeholder="TRY"></div>
      <div class="grow"><label>Название</label><input id="cur_name" placeholder="Турецкая лира"></div>
      <div class="grow"><label>Символ</label><input id="cur_symbol" maxlength="6" placeholder="₺"></div>
      <div class="grow"><label>Заметка</label><input id="cur_notes" placeholder="добавлена вручную"></div>
    </div>
    <div style="margin-top:8px"><button id="run_add_currency">Добавить</button></div>
  </section>

  <section class="card">
    <h2>История загрузок и алерты</h2>
    <div id="activity" class="scroll"><span class="muted">Нет данных.</span></div>
  </section>

  <section class="card">
    <h2>Лог приложения</h2>
    <pre id="log">—</pre>
    <div class="row" style="margin-top:8px"><button id="reload_log">Обновить лог</button></div>
  </section>

 </div>
</main>
<div class="toast" id="toast"></div>
"""

HTML_JS = r"""
const $ = (id) => document.getElementById(id);
const state = {jobId: null, pollTimer: null};
let toastTimer = null;

function esc(value) {
  return String(value === null || value === undefined ? "" : value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function toast(message, ok) {
  const el = $("toast");
  el.textContent = message;
  el.className = "toast" + (ok ? " ok" : "");
  el.style.display = "block";
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.style.display = "none"; }, 5000);
}

async function api(path, options) {
  let resp = null;
  try {
    resp = await fetch(path, options);
  } catch (err) {
    showPanelOffline();
    throw new Error("Панель недоступна: сервер остановлен или соединение потеряно");
  }
  let data = null;
  try { data = await resp.json(); } catch (e) { data = {error: "Некорректный ответ сервера"}; }
  if (!resp.ok) throw new Error((data && data.error) ? data.error : ("HTTP " + resp.status));
  return data;
}

function clearAlert() {
  const box = $("alert");
  box.hidden = true;
  box.innerHTML = "";
}

function showPanelOffline() {
  const box = $("alert");
  box.className = "alert network";
  box.innerHTML = '<span class="kind">панель</span>' +
    "<b>Панель недоступна</b>" +
    '<div class="hint">Не удаётся связаться с локальным сервером панели: он остановлен или порт закрыт. ' +
    "Запустите <code>python3 web_panel.py</code> заново и обновите страницу.</div>";
  box.hidden = false;
}

function renderAlert(error) {
  const box = $("alert");
  if (!error) { clearAlert(); return; }
  const kind = error.kind || "error";
  const details = (error.details || []).map((line) => esc(line)).join("\n");
  box.className = "alert" + (kind === "network" || kind === "timeout" ? " network" : "");
  box.innerHTML = '<span class="kind">' + esc(kind) + "</span>" +
    "<b>" + esc(error.title || "Ошибка") + "</b>" +
    '<div class="hint">' + esc(error.hint || "") + "</div>" +
    (details ? "<pre>" + details + "</pre>" : "");
  box.hidden = false;
}

async function runAction(action, params) {
  try {
    const data = await api("/api/run", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({action: action, params: params || {}})
    });
    state.jobId = data.job.id;
    renderJob(data.job);
    startPolling();
  } catch (err) {
    toast("Ошибка: " + err.message);
  }
}

function startPolling() {
  stopPolling();
  state.pollTimer = setInterval(pollJob, 700);
}

function stopPolling() {
  if (state.pollTimer) { clearInterval(state.pollTimer); state.pollTimer = null; }
}

async function pollJob() {
  if (!state.jobId) { stopPolling(); return; }
  try {
    const job = await api("/api/job?id=" + state.jobId);
    renderJob(job);
    if (job.status !== "running" && job.status !== "queued") {
      stopPolling();
      refreshAll();
      if (job.status === "success") {
        toast("Готово: " + job.title, true);
      } else if (job.status === "failed") {
        const title = (job.error && job.error.title) ? job.error.title : ("Ошибка (код " + job.returncode + ")");
        toast(title + " — подробности в красном блоке над консолью.");
        if (job.error && ["network", "timeout", "format"].indexOf(job.error.kind) !== -1) {
          loadNetcheck();
        }
      } else {
        toast("Задача остановлена.");
      }
    }
  } catch (err) {
    stopPolling();
  }
}

function setButtonsDisabled(disabled) {
  document.querySelectorAll("button[id^='run_'], button[id^='demo_'], [data-action]").forEach((btn) => {
    btn.disabled = disabled;
  });
}

function renderJob(job) {
  const pre = $("console");
  const atBottom = (pre.scrollTop + pre.clientHeight) >= (pre.scrollHeight - 40);
  pre.textContent = (job.lines || []).join("\n");
  if (atBottom) pre.scrollTop = pre.scrollHeight;
  const running = (job.status === "running" || job.status === "queued");
  $("job_state").innerHTML = '<span class="state ' + esc(job.status) + '">' + esc(job.status) + "</span>";
  $("cancel_job").hidden = !running;
  setButtonsDisabled(running);
  if (job.status === "failed") {
    renderAlert(job.error || {kind: "unknown", title: "Команда завершилась с ошибкой",
      hint: "Подробности — в консоли выполнения ниже.", details: []});
  } else {
    clearAlert();
  }
}
"""

HTML_JS += r"""
async function loadStatus() {
  try {
    const s = await api("/api/status");
    renderBadges(s);
    renderCurrencies(s);
    renderActivity(s);
    renderExportInfo(s);
    return s;
  } catch (err) {
    toast("Не удалось получить статус: " + err.message);
    return null;
  }
}

function renderBadges(s) {
  const badges = [];
  const dbOk = !!(s.db && s.db.exists && !s.db.error);
  badges.push('<span class="badge ' + (dbOk ? "ok" : "err") + '">БД: <b>' + (dbOk ? "OK" : "нет") + "</b></span>");
  if (dbOk) badges.push('<span class="badge">размер: <b>' + Math.round((s.db.size_bytes || 0) / 1024) + " КБ</b></span>");
  const c = s.counts || {};
  if (c.exchange_rates !== undefined && c.exchange_rates !== null) badges.push('<span class="badge">курсов: <b>' + c.exchange_rates + "</b></span>");
  if (c.currencies !== undefined && c.currencies !== null) badges.push('<span class="badge">валют: <b>' + c.currencies + "</b></span>");
  if (c.alerts !== undefined && c.alerts !== null) badges.push('<span class="badge">алертов: <b>' + c.alerts + "</b></span>");
  const withData = (s.sources || []).filter((x) => x.max_date);
  if (withData.length) {
    badges.push('<span class="badge">период: <b>' + esc(withData[0].min_date || "?") + " — " + esc(withData[0].max_date) + "</b></span>");
  }
  badges.push('<span class="badge">python: <b>' + esc((s.python || "").split("/").pop()) + "</b></span>");
  if (s.active_job) badges.push('<span class="badge err">задача: <b>' + esc(s.active_job.title) + "</b></span>");
  $("badges").innerHTML = badges.join("");
}

function renderCurrencies(s) {
  const currencies = s.currencies || [];
  const sources = s.sources || [];
  const migrations = s.migrations || [];
  let html = "<h3>Валюты (" + currencies.length + ")</h3>";
  html += "<table><tr><th>Код</th><th>Название</th><th>Символ</th><th>Активна</th><th>Заметка</th></tr>";
  if (!currencies.length) html += '<tr><td colspan="5" class="muted">Валют нет — выполните init-db.</td></tr>';
  currencies.forEach((c) => {
    html += "<tr><td><b>" + esc(c.code) + "</b></td><td>" + esc(c.name) + "</td><td>" + esc(c.symbol) +
      "</td><td>" + (c.is_active ? "да" : "нет") + "</td><td>" + esc(c.notes) + "</td></tr>";
  });
  html += "</table>";
  html += "<h3>Источники (" + sources.length + ")</h3>";
  html += "<table><tr><th>Код</th><th>Тип</th><th>База</th><th>Курсов</th><th>Период</th></tr>";
  if (!sources.length) html += '<tr><td colspan="5" class="muted">Источники не зарегистрированы.</td></tr>';
  sources.forEach((x) => {
    const rates = (x.rates === null || x.rates === undefined) ? 0 : x.rates;
    html += "<tr><td><b>" + esc(x.code) + "</b></td><td>" + esc(x.source_type) + "</td><td>" +
      esc(x.base_currency) + '</td><td class="num">' + rates + "</td><td>" +
      esc((x.min_date || "—") + " … " + (x.max_date || "—")) + "</td></tr>";
  });
  html += "</table>";
  html += "<h3>Миграции (" + migrations.length + ")</h3><div class=\"muted\">";
  html += migrations.map((m) => "v" + String(m.version).padStart(3, "0") + " · " + esc(m.filename)).join("<br>") || "нет";
  html += "</div>";
  $("currencies").innerHTML = html;
}
"""

HTML_JS += r"""
function renderActivity(s) {
  const logs = s.last_fetch || [];
  const alerts = s.alerts || [];
  let html = "<h3>Последние загрузки</h3>";
  html += "<table><tr><th>#</th><th>Источник</th><th>Начало</th><th>Статус</th><th>Записей</th><th>Из кэша</th><th>Ошибка</th></tr>";
  if (!logs.length) html += '<tr><td colspan="7" class="muted">Загрузок ещё не было.</td></tr>';
  logs.forEach((f) => {
    const cls = (f.status === "success") ? "pos" : "neg";
    html += "<tr><td>" + esc(f.id) + "</td><td>" + esc(f.source_code) + "</td><td>" + esc(f.started_at) +
      '</td><td class="' + cls + '">' + esc(f.status) + '</td><td class="num">' + (f.records_saved || 0) +
      "</td><td>" + (f.from_cache ? "да" : "нет") + '</td><td class="neg">' + esc(f.error_message || "") + "</td></tr>";
  });
  html += "</table>";
  html += "<h3>Алерты (" + alerts.length + ")</h3>";
  html += "<table><tr><th>Дата</th><th>Валюта</th><th>Курс</th><th>Z</th><th>Сообщение</th></tr>";
  if (!alerts.length) html += '<tr><td colspan="5" class="muted">Алертов нет.</td></tr>';
  alerts.forEach((a) => {
    html += "<tr><td>" + esc(a.rate_date) + "</td><td><b>" + esc(a.currency_code) + '</b></td><td class="num">' +
      esc(a.rate) + '</td><td class="num">' + esc(a.z_score) + "</td><td>" + esc(a.message) + "</td></tr>";
  });
  html += "</table>";
  $("activity").innerHTML = html;
}

function renderExportInfo(s) {
  const out = s.outputs || {};
  const report = out.report || {};
  const csv = out.csv || {};
  const parts = [
    "report.json: " + (report.exists ? esc(report.mtime) + " (" + Math.round((report.size || 0) / 1024) + " КБ)" : "нет"),
    "rates.csv: " + (csv.exists ? esc(csv.mtime) : "нет"),
    "графиков: " + ((out.charts || []).length)
  ];
  $("export_info").textContent = parts.join(" · ");
}

async function loadCharts() {
  try {
    const data = await api("/api/charts");
    const charts = data.charts || [];
    if (!charts.length) {
      $("charts").innerHTML = '<span class="muted">Графиков пока нет — нажмите «Построить графики».</span>';
      return;
    }
    $("charts").innerHTML = charts.map((c) =>
      '<a class="chart" href="' + esc(c.url) + '" target="_blank" rel="noopener">' +
      '<img src="' + esc(c.url) + '" alt="' + esc(c.name) + '">' +
      '<div class="meta">' + esc(c.name) + "<br>" + esc(c.mtime) + "</div></a>"
    ).join("");
  } catch (err) { /* тихо */ }
}
"""

HTML_JS += r"""
async function loadReport() {
  try {
    const data = await api("/api/report");
    if (!data.report) {
      $("report").innerHTML = '<span class="muted">Отчёта нет (output/report.json отсутствует). Выполните «Анализ» или «Экспорт JSON».</span>';
      return;
    }
    const rep = data.report;
    if (rep.error) { $("report").innerHTML = '<span class="neg">' + esc(rep.error) + "</span>"; return; }
    let html = '<div class="muted">Источник: <b>' + esc(rep.source_code) + "</b> · база: <b>" + esc(rep.base_currency) +
      "</b> · период: <b>" + esc(rep.period.start_date) + " — " + esc(rep.period.end_date) +
      "</b> · валют: <b>" + esc(rep.currencies_count) + "</b></div>";
    html += "<h3>Статистика по валютам</h3><table><tr><th>Валюта</th><th>Набл.</th><th>Старт</th><th>Финиш</th>" +
      "<th>Изм., %</th><th>Волат., %</th><th>SMA7</th><th>SMA14</th><th>Выбр.</th></tr>";
    (rep.stats || []).forEach((st) => {
      const pct = Number(st.change_pct || 0);
      const cls = pct >= 0 ? "pos" : "neg";
      html += "<tr><td><b>" + esc(st.currency_code) + '</b></td><td class="num">' + esc(st.observations) +
        '</td><td class="num">' + esc(st.start_rate) + '</td><td class="num">' + esc(st.end_rate) +
        '</td><td class="num ' + cls + '">' + (pct >= 0 ? "+" : "") + pct.toFixed(2) +
        '</td><td class="num">' + Number(st.daily_volatility_pct || 0).toFixed(3) +
        '</td><td class="num">' + Number(st.latest_sma_short || 0).toFixed(4) +
        '</td><td class="num">' + Number(st.latest_sma_long || 0).toFixed(4) +
        '</td><td class="num">' + esc(st.outliers_count || 0) + "</td></tr>";
    });
    html += "</table>";
    const outliers = rep.outliers || [];
    if (outliers.length) {
      html += "<h3>Выбросы (" + outliers.length + ")</h3><table><tr><th>Дата</th><th>Валюта</th><th>Курс</th>" +
        "<th>Дн. изм., %</th><th>Z-score</th><th>Метод</th></tr>";
      outliers.slice(0, 15).forEach((o) => {
        html += "<tr><td>" + esc(o.rate_date) + "</td><td><b>" + esc(o.currency_code) + '</b></td><td class="num">' +
          esc(o.rate) + '</td><td class="num">' + Number(o.daily_return_pct || 0).toFixed(2) +
          '</td><td class="num">' + Number(o.z_score || 0).toFixed(2) + "</td><td>" + esc(o.method) + "</td></tr>";
      });
      html += "</table>";
    }
    const corr = rep.top_correlations || [];
    if (corr.length) {
      html += "<h3>Топ корреляций</h3><table><tr><th>Пара</th><th>Корреляция</th></tr>";
      corr.slice(0, 10).forEach((c) => {
        html += "<tr><td>" + esc(c.currency_a) + " / " + esc(c.currency_b) + '</td><td class="num">' +
          Number(c.correlation || 0).toFixed(3) + "</td></tr>";
      });
      html += "</table>";
    }
    $("report").innerHTML = html;
  } catch (err) { /* тихо */ }
}

async function loadLogs() {
  try {
    const data = await api("/api/logs?lines=200");
    const pre = $("log");
    pre.textContent = data.text || "(лог пуст)";
    pre.scrollTop = pre.scrollHeight;
  } catch (err) { /* тихо */ }
}
"""

HTML_JS += r"""
async function loadNetcheck() {
  $("netcheck").innerHTML = '<span class="muted">Проверяю доступность источников…</span>';
  $("netcheck_meta").textContent = "";
  try {
    const data = await api("/api/netcheck");
    const rows = (data.results || []).map((r) => {
      const cls = r.reachable ? (r.ok ? "green" : "yellow") : "red";
      const status = (r.status !== null && r.status !== undefined) ? ("HTTP " + r.status) : (r.error || "нет ответа");
      return '<div class="ok-row"><span class="dot ' + cls + '"></span>' +
        '<span class="name">' + esc(r.name) + "</span>" +
        '<span class="' + (r.reachable ? "" : "neg") + '">' + esc(status) + "</span>" +
        '<span class="meta">' + esc((r.elapsed_ms || 0) + " мс") + "<br>" + esc(r.url) + "</span></div>";
    }).join("");
    const summary = data.internet
      ? '<span class="pos">Интернет есть: хотя бы один источник отвечает</span>'
      : '<span class="neg">Интернета нет: ни один источник не отвечает</span>';
    $("netcheck").innerHTML = summary + rows;
    $("netcheck_meta").textContent = "проверено " + data.checked_at;
  } catch (err) {
    $("netcheck").innerHTML = '<span class="neg">' + esc(err.message) + "</span>";
  }
}
"""

HTML_JS += r"""
async function loadSettings() {
  try {
    const tg = await api("/api/settings");
    $("tg_enabled").checked = !!tg.enabled;
    $("tg_chat").value = tg.chat_id || "";
    $("tg_token").value = "";
    $("tg_hint").textContent = tg.has_token ? ("токен задан: " + tg.token_hint) : "токен не задан";
  } catch (err) { /* тихо */ }
}

async function saveTelegram() {
  try {
    const tg = await api("/api/settings/telegram", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        enabled: $("tg_enabled").checked,
        bot_token: $("tg_token").value.trim(),
        chat_id: $("tg_chat").value.trim()
      })
    });
    $("tg_token").value = "";
    $("tg_hint").textContent = tg.has_token ? ("токен задан: " + tg.token_hint) : "токен не задан";
    toast("Настройки Telegram сохранены в .env", true);
  } catch (err) {
    toast("Не удалось сохранить: " + err.message);
  }
}

async function refreshAll() {
  await loadStatus();
  loadCharts();
  loadReport();
  loadLogs();
}

function wire() {
  $("refresh_all").onclick = refreshAll;
  $("reload_log").onclick = loadLogs;
  $("clear_console").onclick = () => { $("console").textContent = ""; };
  $("cancel_job").onclick = async () => {
    if (!state.jobId) return;
    try {
      await api("/api/job/cancel", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({id: state.jobId})
      });
      toast("Запрошена остановка задачи", true);
    } catch (err) { toast("Не удалось остановить: " + err.message); }
  };
  document.querySelectorAll("[data-action]").forEach((btn) => {
    btn.onclick = () => runAction(btn.getAttribute("data-action"));
  });
  $("run_pipeline").onclick = () => runAction("pipeline", {
    source: $("pipe_source").value, days: $("pipe_days").value, focus: $("pipe_focus").value
  });
  $("run_fetch").onclick = () => runAction("fetch", {
    source: $("fetch_source").value, days: $("fetch_days").value,
    start_date: $("fetch_start").value, end_date: $("fetch_end").value,
    no_cache: $("fetch_nocache").checked
  });
  $("run_analyze").onclick = () => runAction("analyze", {
    source: $("ana_source").value, currencies: $("ana_currencies").value
  });
  $("run_plot").onclick = () => runAction("plot", {
    source: $("ana_source").value, focus: $("ana_focus").value
  });
  $("run_export_json").onclick = () => runAction("export", {fmt: "json", source: $("exp_source").value});
  $("run_export_csv").onclick = () => runAction("export", {fmt: "csv", source: $("exp_source").value});
  $("run_notify_dry").onclick = () => runAction("notify", {source: $("tg_source").value, dry_run: true});
  $("run_notify").onclick = () => runAction("notify", {source: $("tg_source").value, dry_run: false});
  $("save_tg").onclick = saveTelegram;
  $("run_schedule").onclick = () => runAction("schedule-once", {
    source: $("sch_source").value, days: $("sch_days").value, dry_run_notify: $("sch_dry").checked
  });
  $("run_add_currency").onclick = () => runAction("add-currency", {
    code: $("cur_code").value, name: $("cur_name").value,
    symbol: $("cur_symbol").value, notes: $("cur_notes").value
  });
  $("run_netcheck").onclick = loadNetcheck;
  $("demo_offline").onclick = () => runAction("demo-offline");
  $("demo_timeout").onclick = () => runAction("demo-timeout");
  $("demo_format").onclick = () => runAction("demo-format");
  $("demo_unknown_source").onclick = () => runAction("demo-unknown-source");
  $("demo_bad_export").onclick = () => runAction("demo-bad-export");
  $("demo_bad_telegram").onclick = () => runAction("demo-bad-telegram");
}

async function init() {
  wire();
  const s = await loadStatus();
  loadCharts();
  loadReport();
  loadLogs();
  loadSettings();
  loadNetcheck();
  if (s && s.active_job) {
    state.jobId = s.active_job.id;
    startPolling();
  }
}

init();
"""

PAGE = HTML_HEAD + HTML_BODY + "<script>" + HTML_JS + "</script>\n</body>\n</html>\n"


# --------------------------------------------------------------------------- #
# HTTP-обработчик
# --------------------------------------------------------------------------- #


class PanelHandler(BaseHTTPRequestHandler):
    server_version = "CurrencyMonitorPanel/1.0"

    # --- низкоуровневые ответы ------------------------------------------------

    def log_message(self, fmt: str, *args) -> None:
        text = fmt % args
        if "/api/job" in text:
            return
        sys.stderr.write("  [panel] " + text + "\n")

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _json(self, payload, code: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8")

    def _html(self, markup: str, code: int = 200) -> None:
        self._send(code, markup.encode("utf-8"), "text/html; charset=utf-8")

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ValueError("некорректный Content-Length") from None
        if length <= 0:
            return {}
        if length > 1_000_000:
            raise ValueError("слишком большой запрос")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError(str(exc)) from exc
        if not isinstance(data, dict):
            raise ValueError("ожидается JSON-объект")
        return data

    # --- GET ------------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802 - имя задано базовым классом
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        try:
            if path in ("/", "/index.html"):
                self._html(PAGE)
            elif path == "/favicon.ico":
                self._send(204, b"", "image/x-icon")
            elif path == "/api/status":
                self._json(build_status())
            elif path == "/api/jobs":
                self._json({"jobs": list_jobs()})
            elif path == "/api/job":
                self._handle_job(query)
            elif path == "/api/charts":
                self._json({"charts": list_charts(), "outputs": build_outputs_info()})
            elif path.startswith("/chart/"):
                self._handle_chart(path)
            elif path == "/api/report":
                self._json({"report": read_report()})
            elif path == "/api/logs":
                self._handle_logs(query)
            elif path == "/api/settings":
                self._json(telegram_settings())
            elif path == "/api/netcheck":
                self._json(netcheck())
            elif path.startswith("/demo/bad-frankfurter"):
                # Демо «неожиданный формат ответа»: на любой запрос отдаём HTML вместо JSON
                self._send(200, b"<html><body>not a json</body></html>", "text/html; charset=utf-8")
            else:
                self._json({"error": "Не найдено"}, code=404)
        except Exception as exc:  # pragma: no cover - защита от неожиданных сбоев
            self._json({"error": f"Внутренняя ошибка: {exc}"}, code=500)

    def _handle_job(self, query: dict) -> None:
        raw = (query.get("id") or [""])[0]
        try:
            job_id = int(raw)
        except ValueError:
            self._json({"error": "Некорректный id задачи"}, code=400)
            return
        job = get_job(job_id)
        if job is None:
            self._json({"error": "Задача не найдена"}, code=404)
            return
        self._json(job.snapshot(with_lines=True))

    def _handle_chart(self, path: str) -> None:
        name = path[len("/chart/"):]
        allowed = {p.name for p in CHARTS_DIR.glob("*.png")} if CHARTS_DIR.exists() else set()
        target = CHARTS_DIR / name
        if name not in allowed or not target.is_file():
            self._json({"error": "Файл не найден"}, code=404)
            return
        self._send(200, target.read_bytes(), "image/png")

    def _handle_logs(self, query: dict) -> None:
        raw = (query.get("lines") or ["200"])[0]
        try:
            lines = int(raw)
        except ValueError:
            lines = 200
        self._json({"text": tail_log(lines)})

    # --- POST -----------------------------------------------------------------

    def do_POST(self) -> None:  # noqa: N802 - имя задано базовым классом
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            payload = self._read_json()
        except ValueError as exc:
            self._json({"error": f"Некорректный JSON: {exc}"}, code=400)
            return
        try:
            if path == "/api/run":
                self._handle_run(payload)
            elif path == "/api/job/cancel":
                self._handle_cancel(payload)
            elif path == "/api/settings/telegram":
                try:
                    self._json(update_telegram_settings(payload))
                except ValueError as exc:
                    self._json({"error": str(exc)}, code=400)
            else:
                self._json({"error": "Не найдено"}, code=404)
        except Exception as exc:  # pragma: no cover - защита от неожиданных сбоев
            self._json({"error": f"Внутренняя ошибка: {exc}"}, code=500)

    def _handle_run(self, payload: dict) -> None:
        action = str(payload.get("action") or "").strip()
        params = payload.get("params") or {}
        if not isinstance(params, dict):
            self._json({"error": "params должен быть объектом"}, code=400)
            return
        try:
            title, steps = build_steps(action, params)
        except ValueError as exc:
            self._json({"error": str(exc)}, code=400)
            return
        running = active_job()
        if running is not None:
            self._json(
                {
                    "error": f"Уже выполняется задача «{running.title}» — дождитесь её завершения.",
                    "job": running.snapshot(with_lines=False),
                },
                code=409,
            )
            return
        job = start_job(title, steps)
        self._json({"job": job.snapshot(with_lines=True)})

    def _handle_cancel(self, payload: dict) -> None:
        try:
            job_id = int(payload.get("id"))
        except (TypeError, ValueError):
            self._json({"error": "Некорректный id задачи"}, code=400)
            return
        job = get_job(job_id)
        if job is None:
            self._json({"error": "Задача не найдена"}, code=404)
            return
        terminated = cancel_job(job)
        self._json({"ok": True, "terminated": terminated, "job": job.snapshot(with_lines=False)})


# --------------------------------------------------------------------------- #
# Точка входа
# --------------------------------------------------------------------------- #


def main() -> int:
    parser = argparse.ArgumentParser(description="Веб-панель управления сервисом Currency Monitor")
    parser.add_argument("--host", default="127.0.0.1", help="Адрес прослушивания (по умолчанию только локальный).")
    parser.add_argument("--port", type=int, default=8080, help="Порт (по умолчанию 8080).")
    parser.add_argument("--no-browser", action="store_true", help="Не открывать браузер автоматически.")
    args = parser.parse_args()

    global PANEL_PORT
    PANEL_PORT = args.port

    if not (ROOT / "config.yaml").exists():
        print(f"[ERROR] Не найден config.yaml в {ROOT}. Запустите панель из каталога проекта.", file=sys.stderr)
        return 2

    server = ThreadingHTTPServer((args.host, args.port), PanelHandler)
    server.daemon_threads = True
    url = f"http://{args.host}:{args.port}/"
    print("=" * 68)
    print("  Currency Monitor — веб-панель управления")
    print(f"  Проект:  {ROOT}")
    print(f"  Python:  {PYTHON}")
    print(f"  Панель:  {url}")
    print("  Остановка: Ctrl+C")
    print("=" * 68, flush=True)
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановка панели...")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
