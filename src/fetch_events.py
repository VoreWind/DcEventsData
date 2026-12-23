"""Список мероприятий danceconvention.net по годам → data/processed/events.csv.

Запуск самостоятельно:
    python -m src.fetch_events [--years-from 2013] [--years-to 2026] [--force]

Сырые ответы всех годов сохраняются в data/raw/eventsarchive_loadyear/<год>.json
(полностью, без фильтрации — кэш). В events.csv попадают только мероприятия
с тегом WSDC (constants.AFFILIATION_FILTER).
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import date

from src import constants
from src.api_client import ApiError, post_form_json, save_raw


def load_year(year: int, force: bool = False) -> list:
    """Возвращает список событий года; качает только если ещё не скачаны."""
    raw_path = constants.RAW_DIR / constants.ENDPOINT_EVENTS_ARCHIVE / f"{year}.json"
    if raw_path.exists() and not force:
        try:
            with open(raw_path, encoding="utf-8") as fh:
                return json.load(fh)
        except (ValueError, OSError) as exc:
            raise ApiError(f"повреждённый кэш {raw_path}: {exc}") from exc

    url = f"{constants.BASE_URL}/eventdirector/ru/eventsarchive:loadYear?t:ac={year}"
    referer = f"{constants.BASE_URL}/eventdirector/ru/eventsarchive"
    events = post_form_json(url, {"year": str(year)}, referer=referer)
    if not isinstance(events, list):
        raise ApiError(f"ответ loadYear за {year} не массив: {type(events).__name__}")
    save_raw(constants.ENDPOINT_EVENTS_ARCHIVE, year, events, force=force)
    return events


def main() -> int:
    parser = argparse.ArgumentParser(description="Собрать WSDC-мероприятия по годам в events.csv")
    parser.add_argument("--years-from", type=int, default=2013, help="первый год архива")
    parser.add_argument("--years-to", type=int, default=date.today().year, help="последний год")
    parser.add_argument("--force", action="store_true", help="перезаписать сырые ответы годов")
    args = parser.parse_args()

    if args.years_from > args.years_to:
        print("ОШИБКА: years-from больше years-to", file=sys.stderr)
        return 1

    rows: list[list[object]] = []
    print(f"{'год':<6}{'всего':<8}{constants.AFFILIATION_FILTER:<8}")
    try:
        for year in range(args.years_from, args.years_to + 1):
            events = load_year(year, force=args.force)
            wsdc = [e for e in events
                    if constants.AFFILIATION_FILTER in e.get("affiliations", [])]
            print(f"{year:<6}{len(events):<8}{len(wsdc):<8}")
            for e in wsdc:
                rows.append([e["eventId"], e["name"], year,
                             constants.BASE_URL + e["eventPage"]])
    except ApiError as exc:
        print(f"ОШИБКА: {exc}", file=sys.stderr)
        return 1

    out_path = constants.PROCESSED_DIR / "events.csv"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["event_id", "name", "year", "url"])
        writer.writerows(rows)

    print(f"\nСохранено: {out_path} ({len(rows)} строк {constants.AFFILIATION_FILTER}-мероприятий)")
    print("Примечание: в events.csv только базовые колонки; для дат/локации/страны "
          "выполните python -m src.enrich_events --write")
    return 0


if __name__ == "__main__":
    sys.exit(main())