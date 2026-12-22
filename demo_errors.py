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


def run_case(
    name: str,
    args: list[str],
    *,
    env: dict[str, str],
    timeout: float = 45.0,
    expect_nonzero: bool = True,
) -> bool:
    print(f"\n--- Кейс: {name} ---")
    print("+", " ".join(args))
    t0 = time.monotonic()
    try:
        proc = subprocess.run(args, env=env, timeout=timeout, capture_output=True, text=True)
        elapsed = time.monotonic() - t0
        out = (proc.stdout + "\n" + proc.stderr).strip()
        lines = "\n".join(out.splitlines()[-10:]) if out else "(пустой вывод)"
        print(lines)
        ok = (proc.returncode != 0) if expect_nonzero else (proc.returncode == 0)
        print(f"Результат ({elapsed:.2f} с): {'OK (ошибка корректно перехвачена)' if ok else 'UNEXPECTED'}")
        return ok
    except subprocess.TimeoutExpired:
        print(f"Результат: TIMEOUT (>{timeout} с)")
        return False


def main() -> int:
    root = Path(__file__).resolve().parent
    os.chdir(root)
    py = resolve_python(root)

    tmp_dir = Path(tempfile.mkdtemp(prefix="cm_err_demo_"))
    results: list[tuple[str, bool]] = []

    try:
        base_env = os.environ.copy()
        base_env.pop("VIRTUAL_ENV", None)
        base_env["CURRENCY_MONITOR_DB_PATH"] = str(tmp_dir / "demo.db")
        base_env["CURRENCY_MONITOR_CACHE_DIR"] = str(tmp_dir / "cache")

        # 1. Инициализация временной БД
        results.append((
            "init-db (временная БД)",
            run_case("init-db", [py, "-m", "currency_monitor", "init-db"], env=base_env, expect_nonzero=False),
        ))

        # 2. Неизвестный источник
        results.append((
            "unknown source",
            run_case(
                "неизвестный источник",
                [py, "-m", "currency_monitor", "fetch", "--source", "bad_source"],
                env=base_env,
                expect_nonzero=True,
            ),
        ))

        # 3. Неверный формат экспорта
        results.append((
            "invalid export format",
            run_case(
                "неверный формат экспорта",
                [py, "-m", "currency_monitor", "export", "--format", "xml", "--source", "frankfurter"],
                env=base_env,
                expect_nonzero=True,
            ),
        ))

        # 4. Неверный токен Telegram -> HTTP 401 (если есть сеть)
        bad_tg_env = base_env.copy()
        bad_tg_env["TELEGRAM_ENABLED"] = "true"
        bad_tg_env["TELEGRAM_BOT_TOKEN"] = "000000000:INVALID_TOKEN_DEMO"
        bad_tg_env["TELEGRAM_CHAT_ID"] = "123456"
        results.append((
            "telegram 401 unauthorized",
            run_case(
                "неверный токен Telegram",
                [py, "-m", "currency_monitor", "notify", "--source", "frankfurter"],
                env=bad_tg_env,
                timeout=25.0,
                expect_nonzero=True,
            ),
        ))

        # 5. Сетевой таймаут/ошибка ЦБ РФ с retry + backoff (короткий таймаут для демо)
        cbr_env = base_env.copy()
        cbr_env["CURRENCY_MONITOR_HTTP_TIMEOUT"] = "2"
        results.append((
            "cbr_html timeout & retry",
            run_case(
                "таймаут и retry на cbr_html",
                [py, "-m", "currency_monitor", "fetch", "--source", "cbr_html", "--days", "1"],
                env=cbr_env,
                timeout=35.0,
                expect_nonzero=True,
            ),
        ))

        # 6. Набор целевых тестов на ошибки парсеров, кэша, HTTP и сервиса
        results.append((
            "pytest error/edge cases",
            run_case(
                "pytest негативные сценарии",
                [
                    py, "-m", "pytest", "-q",
                    "tests/test_collectors.py",
                    "tests/test_service.py",
                    "tests/test_notifier_and_scheduler.py",
                ],
                env=base_env,
                timeout=120.0,
                expect_nonzero=False,
            ),
        ))

    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    print("\n=== Итог демонстрации обработки ошибок ===")
    for name, ok in results:
        print(f"- [{'PASS' if ok else 'FAIL'}] {name}")

    return 0 if all(ok for _, ok in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())