"""Скачивание PDF раундов (scoresLink) мероприятий страны EVENT_COUNTRY.

Запуск самостоятельно:
    python -m src.fetch_pdfs [--limit N] [--force] [--skip-missing]

Источник roundId/scoresLink — data/raw/eventpage_results/<eventId>.json
(итерация 13 PLAN.md; аудит 2026-12-28: 1070 раундов RU-выборки, у всех есть
scoresLink, 2015–2026). Файлы → data/raw/roundscores/<roundId>.pdf.
Политика как в AGENTS.md: задержка 1.5 с, ретраи 3 с exponential backoff,
атомарная запись; уже скачанные пропускаются (кроме --force).
Нестандартный ответ (не PDF) — прерывание с записью в лог, НЕ пропуск.
Исключение (решение пользователя 2026-12-28): с --skip-missing недоступные
на сайте файлы (403 при живых соседях) фиксируются в data/missing_pdfs.csv
(roundId, event_id, round_name, year, status) и не блокируют запуск — это
НЕ «молча пропустить»: каждый пропуск в CSV и логе.
Прогресс: stdout и data/fetch_pdfs.log.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from src import constants
from src.api_client import ApiError, get_binary, save_raw_bytes

LOG_PATH = constants.DATA_DIR / "fetch_pdfs.log"
MISSING_CSV = constants.DATA_DIR / "missing_pdfs.csv"
MISSING_COLUMNS = ["round_id", "event_id", "round_name", "year", "status", "logged_at"]
PDF_MAGIC = b"%PDF-"
MIN_PDF_BYTES = 200
# Последовательные «недоступные» файлы подряд — признак блокировки сессии,
# а не per-file проблем сайта; запуск прерываем (правило 4 AGENTS.md).
CONSECUTIVE_MISSING_LIMIT = 20


def log(message: str, stream=None) -> None:
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {message}"
    print(line, flush=True)
    if stream is not None:
        stream.write(line + "\n")
        stream.flush()


def iter_rounds(node):
    """Рекурсивный обход JSON: словари с roundId и scoresLink."""
    if isinstance(node, dict):
        if "roundId" in node and isinstance(node.get("scoresLink"), str):
            yield node
        for value in node.values():
            yield from iter_rounds(value)
    elif isinstance(node, list):
        for item in node:
            yield from iter_rounds(item)


def collect_rounds(event_id: str) -> list[dict]:
    """Раунды мероприятия из сырого JSON его результатов."""
    path = constants.RAW_DIR / constants.ENDPOINT_EVENT_RESULTS / f"{event_id}.json"
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    return list(iter_rounds(data))


def validate_pdf(data: bytes, round_id: str) -> None:
    """Проверка «это PDF»: магия %PDF и разумный размер. Иначе — ApiError."""
    if not data.startswith(PDF_MAGIC):
        head = repr(data[:80])
        raise ApiError(f"раунд {round_id}: ответ не PDF (начало: {head}) — "
                       f"прерываю запуск, не глотаю (AGENTS.md, правило 4)")
    if len(data) < MIN_PDF_BYTES:
        raise ApiError(f"раунд {round_id}: PDF подозрительно мал ({len(data)} байт)")


def _is_missing_error(message: str) -> bool:
    """Per-file недоступность (не блокировка сессии): 401/403/404 или ответ не PDF.

    Сайт на один и тот же недоступный файл отвечает то 401, то 403 (наблюдение
    2026-12-28, раунд 6566981: соседние файлы в это же время отдают 200),
    поэтому оба кода — per-file пропуск, а не блокировка сессии.
    """
    return ("HTTP 401" in message or "HTTP 403" in message or "HTTP 404" in message
            or "не PDF" in message or "подозрительно мал" in message)


def _missing_status(message: str) -> str:
    for code in ("401", "403", "404", "500"):
        if f"HTTP {code}" in message:
            return f"HTTP {code}"
    if "не PDF" in message:
        return "ответ не PDF"
    return "подозрительно мал"


def _write_missing_csv(new_rows: dict[str, dict]) -> None:
    """Объединяет записи пропусков с существующим файлом (строки прошлых
    запусков про раунды, не входившие в этот запуск, сохраняются)."""
    old: dict[str, dict] = {}
    if MISSING_CSV.exists():
        with open(MISSING_CSV, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                old[row["round_id"]] = row
    old.update(new_rows)
    with open(MISSING_CSV, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=MISSING_COLUMNS)
        writer.writeheader()
        for row in sorted(old.values(), key=lambda r: int(r["year"]), ):
            writer.writerow({c: row.get(c, "") for c in MISSING_COLUMNS})


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Скачать PDF раундов (scoresLink) мероприятий выборки EVENT_COUNTRY")
    parser.add_argument("--limit", type=int, default=None,
                        help="обработать только N первых раундов")
    parser.add_argument("--force", action="store_true", help="перекачать уже существующие")
    parser.add_argument("--skip-missing", action="store_true",
                        help="недоступные на сайте файлы (403/404/не-PDF) фиксировать "
                             "в data/missing_pdfs.csv и продолжать (решение 2026-12-28)")
    args = parser.parse_args()

    events_path = constants.PROCESSED_DIR / "events.csv"
    if not events_path.exists():
        log(f"ОШИБКА: нет {events_path} — сначала выполните python -m src.fetch_events")
        return 1
    with open(events_path, encoding="utf-8", newline="") as fh:
        selection = {r["event_id"]: r for r in csv.DictReader(fh)
                     if r.get("country") == constants.EVENT_COUNTRY}

    rounds: dict[str, dict] = {}
    for event_id in selection:
        for round_info in collect_rounds(event_id):
            rid = str(round_info["roundId"])
            link = round_info["scoresLink"]
            m = re.search(r"(\d+)\.pdf$", link)
            if not m:
                log(f"ОШИБКА: раунд {rid} события {event_id}: нестандартный scoresLink "
                    f"{link!r} — прерываю запуск")
                return 1
            if m.group(1) != rid:
                log(f"ОШИБКА: раунд {rid}: scoresLink указывает на {m.group(1)} — "
                    f"прерываю запуск")
                return 1
            entry = rounds.setdefault(rid, {"round": round_info, "years": set(),
                                            "events": set()})
            entry["years"].add(selection[event_id]["year"])
            entry["events"].add(event_id)

    if not rounds:
        log("ОШИБКА: ни одного раунда со scoresLink в выборке — прерываю")
        return 1
    ordered = sorted(rounds.items(), key=lambda kv: min(kv[1]["years"]))
    if args.limit is not None:
        ordered = ordered[:args.limit]

    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_PATH, "a", encoding="utf-8") as log_file:
        log(f"=== старт fetch_pdfs: раундов в очереди {len(ordered)}, "
            f"force={args.force} ===", log_file)
        downloaded = cached = 0
        missing: dict[str, dict] = {}
        by_year: Counter = Counter()
        streak = 0
        for index, (rid, entry) in enumerate(ordered, start=1):
            year = min(entry["years"])
            round_info = entry["round"]
            link = constants.BASE_URL + round_info["scoresLink"]
            path = constants.RAW_DIR / constants.ENDPOINT_ROUNDSCORES / f"{rid}.pdf"
            already = path.exists() and not args.force
            try:
                if already:
                    path = save_raw_bytes(constants.ENDPOINT_ROUNDSCORES, rid, b"",
                                          force=False)
                else:
                    data = get_binary(link)
                    validate_pdf(data, rid)
                    path = save_raw_bytes(constants.ENDPOINT_ROUNDSCORES, rid, data)
            except ApiError as exc:
                if not (args.skip_missing and _is_missing_error(str(exc))):
                    log(f"ОШИБКА на раунде {rid} ({round_info.get('roundName')}): {exc} — "
                        f"запуск прерван, перезапустите после устранения", log_file)
                    return 1
                status = _missing_status(str(exc))
                missing[rid] = {"round_id": rid,
                                "event_id": ",".join(sorted(entry["events"])),
                                "round_name": round_info.get("roundName", ""),
                                "year": year, "status": status,
                                "logged_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
                streak += 1
                log(f"[{index}/{len(ordered)}] {rid} {year} "
                    f"{round_info.get('roundName', '?'):<14} ПРОПУЩЕН ({status}) — "
                    f"записан в {MISSING_CSV.name}", log_file)
                if streak >= CONSECUTIVE_MISSING_LIMIT:
                    log(f"ОШИБКА: {streak} недоступных файлов подряд — похоже на "
                        f"блокировку сессии, а не per-file проблему; запуск прерван",
                        log_file)
                    return 1
                continue
            streak = 0
            if already:
                cached += 1
                status = "из кэша"
            else:
                downloaded += 1
                status = "скачано"
            by_year[year] += 1
            log(f"[{index}/{len(ordered)}] {rid} {year} "
                f"{round_info.get('roundName', '?'):<14} {status}, "
                f"{path.stat().st_size} байт", log_file)

        _write_missing_csv(missing)
        log(f"=== готово: скачано {downloaded}, из кэша {cached}, "
            f"пропущено {len(missing)}, всего в очереди {len(ordered)} ===", log_file)
        log("по годам: " + ", ".join(f"{y}: {n}" for y, n in sorted(by_year.items())),
            log_file)
        if missing:
            log(f"недоступные файлы: {MISSING_CSV} ({len(missing)} шт. за этот запуск)",
                log_file)
    return 0


if __name__ == "__main__":
    sys.exit(main())