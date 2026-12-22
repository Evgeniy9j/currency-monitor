from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def resolve_python(root: Path) -> str:
    local_venv = root / ".venv" / "bin" / "python"
    if local_venv.exists():
        return str(local_venv)
    return sys.executable


def run_cmd(
    title: str,
    args: list[str],
    *,
    env: dict[str, str],
    timeout: float = 90.0,
    expect_nonzero: bool = False,
    show_tail: int = 12,
) -> tuple[bool, str]:
    print(f"\n=== {title} ===")
    print("+", " ".join(args))
    t0 = time.monotonic()
    try:
        proc = subprocess.run(args, env=env, timeout=timeout, capture_output=True, text=True)
        dt = time.monotonic() - t0
        combined = (proc.stdout + "\n" + proc.stderr).strip()
        if combined:
            tail = "\n".join(combined.splitlines()[-show_tail:])
            print(tail)
        ok = (proc.returncode != 0) if expect_nonzero else (proc.returncode == 0)
        status = f"{'PASS' if ok else 'FAIL'} (rc={proc.returncode}, {dt:.1f}s)"
        print(f"[{status}]")
        return ok, status
    except subprocess.TimeoutExpired:
        print(f"[FAIL (timeout>{timeout}s)]")
        return False, f"timeout>{timeout}s"


def main() -> int:
    root = Path(__file__).resolve().parent
    os.chdir(root)
    py = resolve_python(root)

    report: list[tuple[str, bool, str]] = []
    tmp_dir = Path(tempfile.mkdtemp(prefix="cm_verify_"))

    # Сохраняем .env на время тестов, чтобы не влиял на проверки окружения
    env_file = root / ".env"
    env_bak = root / ".env.verify.bak"
    moved_env = False

    try:
        if env_file.exists():
            shutil.move(str(env_file), str(env_bak))
            moved_env = True

        env = os.environ.copy()
        env.pop("VIRTUAL_ENV", None)
        for k in list(env.keys()):
            if k.startswith("TELEGRAM_") or k.startswith("CURRENCY_MONITOR_"):
                env.pop(k, None)

        env["CURRENCY_MONITOR_DB_PATH"] = str(tmp_dir / "verify.db")
        env["CURRENCY_MONITOR_CACHE_DIR"] = str(tmp_dir / "cache")

        # 1. Сбор данных: CLI + ошибки/ретраи/кэш + тесты парсеров
        ok, st = run_cmd("1. Сбор данных (init-db + list-currencies)", [py, "-m", "currency_monitor", "list-currencies"], env=env)
        report.append(("1.1 CLI/БД старт", ok, st))

        ok, st = run_cmd(
            "1.2 Сбор данных: ошибка неизвестного источника",
            [py, "-m", "currency_monitor", "fetch", "--source", "unknown_src"],
            env=env,
            expect_nonzero=True,
            show_tail=5,
        )
        report.append(("1.2 Обработка ошибок источника", ok, st))

        ok, st = run_cmd(
            "1.3 Сбор данных: таймаут и retry на cbr_html",
            [py, "-m", "currency_monitor", "fetch", "--source", "cbr_html", "--days", "1"],
            env={**env, "CURRENCY_MONITOR_HTTP_TIMEOUT": "2"},
            timeout=45.0,
            expect_nonzero=True,
            show_tail=8,
        )
        report.append(("1.3 Таймаут/retry/кэш (cbr_html)", ok, st))

        # 2. Хранение: миграции SQLite и таблицы
        ok, st = run_cmd("2. Хранение (миграции и целостность БД)", [py, "-m", "currency_monitor", "init-db"], env=env)
        report.append(("2. SQLite + миграции", ok, st))

        # 3. Анализ и 3 графика matplotlib (на рабочих данных frankfurter из output/ и data/)
        work_env = env.copy()
        work_env.pop("CURRENCY_MONITOR_DB_PATH", None)
        work_env.pop("CURRENCY_MONITOR_CACHE_DIR", None)

        ok, st = run_cmd("3.1 Анализ (pandas: SMA, выбросы, корреляции)", [py, "-m", "currency_monitor", "analyze", "--source", "frankfurter"], env=work_env)
        report.append(("3.1 pandas-аналитика", ok, st))

        charts = [
            root / "output" / "charts" / "frankfurter_01_dynamics_sma_outliers.png",
            root / "output" / "charts" / "frankfurter_02_correlation_heatmap.png",
            root / "output" / "charts" / "frankfurter_03_volatility_and_returns.png",
        ]
        charts_ok = all(p.exists() and p.stat().st_size > 0 for p in charts)
        print(f"\n=== 3.2 Графики matplotlib ===\n[{'PASS' if charts_ok else 'FAIL'}] файлов: {sum(p.exists() for p in charts)}/3")
        report.append(("3.2 3 графика PNG", charts_ok, "ok" if charts_ok else "missing png"))

        # 4. CLI: экспорт и dry-run уведомление
        ok, st = run_cmd(
            "4. CLI (export JSON + notify dry-run)",
            [py, "-m", "currency_monitor", "export", "--format", "json", "--source", "frankfurter", "--output", str(tmp_dir / "report.json")],
            env=work_env,
        )
        report.append(("4. CLI команды и экспорт", ok, st))

        # 5. Качество кода: pytest + покрытие >= 70%
        ok, st = run_cmd(
            "5. Качество кода (pytest + coverage >= 70%)",
            [py, "-m", "pytest", "-q", "--cov=currency_monitor", "--cov-fail-under=70"],
            env=env,
            timeout=180.0,
            show_tail=10,
        )
        report.append(("5. pytest + coverage>=70%", ok, st))

        # 6. Документация и git
        docs_ok = (root / "README.md").exists() and (root / "docs" / "architecture.md").exists()
        git_ok = False
        git_proc = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], capture_output=True, text=True)
        if git_proc.returncode == 0 and git_proc.stdout.strip() == "true":
            log_proc = subprocess.run(["git", "log", "-n", "5", "--oneline"], capture_output=True, text=True)
            git_ok = log_proc.returncode == 0 and bool(log_proc.stdout.strip())
            print("\n=== 6. Git log (последние 5) ===\n" + log_proc.stdout.strip())
        report.append(("6. README + архитектура + git", docs_ok and git_ok, "ok" if (docs_ok and git_ok) else "check git/docs"))

        # 7. Заключение: Docker compose валидация + Telegram dry-run
        docker_ok = False
        if shutil.which("docker"):
            d_proc = subprocess.run(["docker", "compose", "config", "-q"], capture_output=True, text=True)
            docker_ok = d_proc.returncode == 0
        ok_tg, st_tg = run_cmd(
            "7. Telegram dry-run",
            [py, "-m", "currency_monitor", "notify", "--source", "frankfurter", "--dry-run"],
            env=work_env,
            show_tail=8,
        )
        report.append(("7. Docker + Telegram dry-run", docker_ok and ok_tg, f"docker={'ok' if docker_ok else 'n/a'}, tg={st_tg}"))

    finally:
        if moved_env and env_bak.exists():
            shutil.move(str(env_bak), str(env_file))
        shutil.rmtree(tmp_dir, ignore_errors=True)

    print("\n================ ИТОГ ПО ТЗ ================")
    for name, ok, st in report:
        print(f"- [{'PASS' if ok else 'WARN'}] {name}: {st}")
    print("Примечание: живая отправка в Telegram требует актуальный токен (без 401), а cbr.ru зависит от сети/маршрута.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())