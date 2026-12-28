"""Массовый сбор участников WSDC-мероприятий страны EVENT_COUNTRY с resume.

Запуск самостоятельно:
    python -m src.run_all [--limit N] [--force]

Идемпотентность (итерация 4 PLAN.md): уже скачанные события пропускаются
(исключение — --force); после обрыва перезапуск докачивает только остаток
без дублей и пропусков. Прогресс пишется в stdout и data/run_all.log.
Ошибки API прерывают запуск (AGENTS.md, правило 4) — без «молча пропустить».
"""
from __future__ import annotations

import argparse
import csv
import sys
from datetime import datetime

from src import constants
from src.api_client import ApiError
from src.fetch_participants import fetch_participants, write_csv

LOG_PATH = constants.DATA_DIR / "run_all.log"


def log(message: str, stream=None) -> None:
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {message}"
    print(line, flush=True)
    if stream is not None:
        stream.write(line + "\n")
        stream.flush()


def main() -> int:
    parser = argparse.ArgumentParser(description="Скачать участников всех WSDC-мероприятий")
    parser.add_argument("--limit", type=int, default=None, help="обработать только N первых событий")
    parser.add_argument("--force", action="store_true", help="перезаписать уже скачанное")
    args = parser.parse_args()

    events_path = constants.PROCESSED_DIR / "events.csv"
    if not events_path.exists():
        log(f"ОШИБКА: нет {events_path} — сначала выполните python -m src.fetch_events")
        return 1
    with open(events_path, encoding="utf-8", newline="") as fh:
        # Выборка только страны EVENT_COUNTRY (решение 2026-12-28): иностранные
        # события не скачиваем, иначе повторный запуск вернул бы удалённые
        # из processed foreign participants-CSV.
        events = [r for r in csv.DictReader(fh)
                  if r.get("country") == constants.EVENT_COUNTRY]
    if args.limit is not None:
        events = events[:args.limit]

    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_PATH, "a", encoding="utf-8") as log_file:
        log(f"=== старт run_all: событий в очереди {len(events)}, force={args.force} ===", log_file)
        downloaded = cached = empty = 0
        total_placements = 0
        for index, event in enumerate(events, start=1):
            event_id = int(event["event_id"])
            raw_path = constants.RAW_DIR / constants.ENDPOINT_EVENT_RESULTS / f"{event_id}.json"
            already = raw_path.exists() and not args.force
            try:
                raw_path_after, rows = fetch_participants(event_id, force=args.force)
            except ApiError as exc:
                log(f"ОШИБКА на событии {event_id} ({event['name']}): {exc} — "
                    f"запуск прерван, перезапустите после устранения", log_file)
                return 1
            csv_path = write_csv(event_id, rows)
            if already:
                cached += 1
                status = "из кэша"
            else:
                downloaded += 1
                status = "скачано"
            if not rows:
                empty += 1
            total_placements += len(rows)
            log(f"[{index}/{len(events)}] {event_id} {event['name'][:40]:<40} "
                f"{status}, {len(rows)} placements → {csv_path.name}", log_file)

        log(f"=== готово: скачано {downloaded}, из кэша {cached}, "
            f"событий без конкурсов {empty}, всего placements {total_placements} ===", log_file)
    return 0


if __name__ == "__main__":
    sys.exit(main())