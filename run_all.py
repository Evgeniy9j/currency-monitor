from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path


def resolve_python(root: Path) -> str:
    local_venv = root / ".venv" / "bin" / "python"
    if local_venv.exists():
        return str(local_venv)
    return sys.executable


def run_step(
    title: str,
    args: list[str],
    *,
    timeout: float | None = 120.0,
    check: bool = True,
    env: dict[str, str] | None = None,
) -> tuple[int, str]:
    print(f"\n=== {title} ===")
    print("+", " ".join(args))
    try:
        proc = subprocess.run(args, env=env, timeout=timeout)
        return proc.returncode, "ok" if proc.returncode == 0 else f"exit={proc.returncode}"
    except subprocess.TimeoutExpired:
        msg = f"timeout after {timeout}s"
        print(f"[ERROR] {title}: {msg}")
        if check:
            raise RuntimeError(f"Шаг '{title}' превысил лимит времени ({timeout} с)") from None
        return 124, msg
    except FileNotFoundError as exc:
        msg = f"executable not found: {exc}"
        print(f"[ERROR] {title}: {msg}")
        if check:
            raise RuntimeError(f"Шаг '{title}' не найден: {exc}") from exc
        return 127, msg
    except OSError as exc:
        msg = f"OS error: {exc}"
        print(f"[ERROR] {title}: {msg}")
        if check:
            raise RuntimeError(f"Шаг '{title}' упал с ошибкой ОС: {exc}") from exc
        return 1, msg


def run_pytest_isolated(root: Path, py: str, timeout: float = 180.0) -> tuple[int, str]:
    env_file = root / ".env"
    backup_file = root / ".env.run_all.bak"
    moved = False

    try:
        if env_file.exists():
            shutil.move(str(env_file), str(backup_file))
            moved = True

        clean_env = os.environ.copy()
        clean_env.pop("VIRTUAL_ENV", None)
        for key in list(clean_env.keys()):
            if key.startswith("TELEGRAM_") or key.startswith("CURRENCY_MONITOR_"):
                clean_env.pop(key, None)

        return run_step(
            "Тесты pytest (изолированно от .env)",
            [py, "-m", "pytest", "-q"],
            timeout=timeout,
            check=False,
            env=clean_env,
        )
    finally:
        if moved and backup_file.exists():
            try:
                shutil.move(str(backup_file), str(env_file))
            except OSError as exc:
                print(f"[WARN] Не удалось вернуть .env из бэкапа: {exc}")


def main() -> int:
    started = time.monotonic()
    root = Path(__file__).resolve().parent
    os.chdir(root)
    py = resolve_python(root)

    (root / "output").mkdir(parents=True, exist_ok=True)
    summary: list[tuple[str, int, str]] = []

    steps: list[tuple[str, list[str], float, bool]] = [
        ("Инициализация БД", [py, "-m", "currency_monitor", "init-db"], 60.0, True),
        ("Список валют и миграций", [py, "-m", "currency_monitor", "list-currencies"], 60.0, False),
        ("Загрузка Frankfurter (30 дней)", [py, "-m", "currency_monitor", "fetch", "--source", "frankfurter", "--days", "30"], 120.0, True),
        ("Загрузка ЦБ РФ HTML (7 дней)", [py, "-m", "currency_monitor", "fetch", "--source", "cbr_html", "--days", "7"], 75.0, False),
        ("Аналитика", [py, "-m", "currency_monitor", "analyze", "--source", "frankfurter"], 120.0, True),
        ("Графики (3 PNG)", [py, "-m", "currency_monitor", "plot", "--source", "frankfurter", "--focus", "USD"], 120.0, True),
        ("Экспорт JSON", [py, "-m", "currency_monitor", "export", "--format", "json", "--source", "frankfurter", "--output", "output/report.json"], 60.0, True),
        ("Экспорт CSV", [py, "-m", "currency_monitor", "export", "--format", "csv", "--source", "frankfurter", "--output", "output/rates.csv"], 60.0, True),
        ("Telegram dry-run", [py, "-m", "currency_monitor", "notify", "--source", "frankfurter", "--dry-run"], 60.0, False),
    ]

    try:
        for title, args, timeout, required in steps:
            rc, status = run_step(title, args, timeout=timeout, check=False)
            summary.append((title, rc, status))
            if rc != 0 and required:
                raise RuntimeError(f"Обязательный шаг '{title}' завершился ({status})")
            if rc != 0:
                print(f"[WARN] Необязательный шаг '{title}' пропущен ({status}), продолжаем.")

        rc_test, status_test = run_pytest_isolated(root, py, timeout=180.0)
        summary.append(("pytest", rc_test, status_test))

    except KeyboardInterrupt:
        print("\n[WARN] Остановлено пользователем (Ctrl+C).")
        return 130
    except Exception as exc:
        print(f"\n[ERROR] Пайплайн прерван: {exc}")
        return 1
    finally:
        elapsed = time.monotonic() - started
        print(f"\n=== Сводка ({elapsed:.1f} с) ===")
        for title, rc, status in summary:
            mark = "OK" if rc == 0 else "FAIL"
            print(f"- [{mark}] {title}: {status}")

    return 0 if all(rc == 0 for _, rc, _ in summary if _ != "Загрузка ЦБ РФ HTML (7 дней)") else 1


if __name__ == "__main__":
    raise SystemExit(main())