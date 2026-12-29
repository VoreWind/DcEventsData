"""Список участников мероприятия → data/processed/participants_<event_id>.csv.

Запуск самостоятельно:
    python -m src.fetch_participants --event-id 300926550 [--force]

Slug мероприятия резолвится из data/processed/events.csv (сначала запустите
python -m src.fetch_events). Сырой JSON сохраняется в
data/raw/eventpage_results/<event_id>.json. Пагинации у эндпоинта
results:renderData нет — весь ответ приходит одним JSON.

Одна строка CSV = одно место в раунде (placement). Нормализация имён и
дедупликация — итерация 5, здесь имена сохраняются как есть (включая
скрытые «******* *******»). contest_canonical — каноническое название
конкурса (итерация 9, src/contest_normalize.py): JnJ/Jack'n'Jill/J&J →
«Jack & Jill ...»; словарь — data/processed/contest_map.csv.

Примечание (итерация 15b): скрытые имена в финалах восстанавливаются из PDF
раундов модулем src/mask_recovery.py (правка participants-CSV + name_map).
Повторный запуск этого модуля/ run_all ПЕРЕЗАПИШЕТ participants-CSV из raw
и сотрёт восстановления — затем повторный python -m src.mask_recovery --write
(аналогично примечанию fetch_events про enrich_events).
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

from src import constants
from src.api_client import ApiError, fetch_event_results
from src.contest_normalize import contest_display, load_contest_map

CSV_COLUMNS = [
    "event_id", "contest_id", "contest_name", "contest_canonical",
    "division_type",
    "round_id", "round_name", "is_final", "role",
    "competitor_name", "competitor_city", "competitor_country",
    "partner_name", "partner_city", "partner_country",
    "rank", "interval",
]


def slug_from_events_csv(event_id: int) -> str | None:
    """Ищет url мероприятия в events.csv и возвращает slug из него."""
    events_path = constants.PROCESSED_DIR / "events.csv"
    try:
        with open(events_path, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                if int(row["event_id"]) == event_id:
                    slug = urlparse(row["url"]).path.rsplit("/", 1)[-1]
                    return slug
    except FileNotFoundError:
        return None
    return None


def extract_placements(event_id: int, data: dict,
                       contest_map: dict[str, str] | None = None) -> list[dict]:
    """Разворачивает конкурсы → раунды → rankings в плоский список строк.

    contest_map — сырое contest_name → каноническое имя (contest_map.csv);
    имена вне карты канонизуются детерминированно (contest_display).
    """
    try:
        contests = data["pages"]["eventpage/results"]["results"]
    except (KeyError, TypeError) as exc:
        raise ApiError(f"неожиданная структура ответа results:renderData: {exc}") from exc

    rows: list[dict] = []
    for contest in contests:
        name = contest.get("contestName")
        canonical = (contest_map.get(name) if contest_map else None) \
            or contest_display(name or "")
        for round_ in contest.get("rounds", []):
            for r in round_.get("rankings", []):
                rows.append({
                    "event_id": event_id,
                    "contest_id": contest.get("contestId"),
                    "contest_name": name,
                    "contest_canonical": canonical,
                    "division_type": contest.get("divisionType"),
                    "round_id": round_.get("roundId"),
                    "round_name": round_.get("roundName"),
                    "is_final": round_.get("isFinal"),
                    "role": r.get("competitorRole"),
                    "competitor_name": r.get("competitorName"),
                    "competitor_city": r.get("competitorCityAndState"),
                    "competitor_country": r.get("competitorCountry"),
                    "partner_name": r.get("partnerName"),
                    "partner_city": r.get("partnerCityAndState"),
                    "partner_country": r.get("partnerCountry"),
                    "rank": r.get("rank"),
                    "interval": r.get("interval"),
                })
    return rows


def write_csv(event_id: int, rows: list[dict]) -> Path:
    """Пишет data/processed/participants_<event_id>.csv и возвращает путь."""
    out_path = constants.PROCESSED_DIR / f"participants_{event_id}.csv"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return out_path


def fetch_participants(event_id: int, force: bool = False) -> tuple:
    """Скачивает (или берёт из кэша) сырой JSON и возвращает (путь, строки)."""
    slug = slug_from_events_csv(event_id)
    if slug is None:
        raise ApiError(
            f"мероприятие {event_id} не найдено в {constants.PROCESSED_DIR / 'events.csv'} — "
            f"сначала выполните python -m src.fetch_events"
        )
    raw_path = fetch_event_results(event_id, slug, force=force)
    with open(raw_path, encoding="utf-8") as fh:
        data = json.load(fh)
    return raw_path, extract_placements(event_id, data, load_contest_map())


def main() -> int:
    parser = argparse.ArgumentParser(description="Собрать участников мероприятия в CSV")
    parser.add_argument("--event-id", type=int, required=True, help="числовой eventId")
    parser.add_argument("--force", action="store_true", help="перезаписать сырой JSON")
    args = parser.parse_args()

    try:
        raw_path, rows = fetch_participants(args.event_id, force=args.force)
    except ApiError as exc:
        print(f"ОШИБКА: {exc}", file=sys.stderr)
        return 1

    out_path = write_csv(args.event_id, rows)

    contests = {r["contest_id"] for r in rows}
    rounds = {r["round_id"] for r in rows}
    names = {r["competitor_name"] for r in rows}
    masked = {n for n in names if n and "*" in n}
    print(f"Сырой JSON: {raw_path}")
    print(f"Сохранено: {out_path}")
    print(f"Конкурсов: {len(contests)} | раундов: {len(rounds)} | placements: {len(rows)}")
    print(f"Уникальных строк имён конкурента (без нормализации): {len(names)} "
          f"| скрытых «***»: {len(masked)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())