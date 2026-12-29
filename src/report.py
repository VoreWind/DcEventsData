"""Сводная статистика участников (итерация 6 PLAN.md).

Запуск самостоятельно:
    python -m src.report

Входы:
  - data/processed/name_map.csv        (итерация 5: raw → canonical)
  - data/needs_review.csv              (решения decision=same — явные слияния)
  - data/processed/name_aliases.csv    (итерация 15d: алиасы решений ревью имён)
  - data/processed/participants_*.csv  (итерация 4)
  - data/processed/events.csv          (итерация 2: event_id → год)

Личность = каноническое имя, объединённое слияниями decision=same (union-find).
Маски «******* *******» в подсчёт личностей не входят (анонимны), но
отражаются в сводке. Выход: data/processed/report.csv (вертикальный вид
section,key,value) + краткая текстовая сводка в stdout.
"""
from __future__ import annotations

import csv
import glob
import sys
from collections import defaultdict

from src import constants
from src.dedupe import canonicalize

TOP_OVERLAPS = 50


def build_person_resolver():
    """Возвращает функцию canon → личность по слияниям decision=same."""
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:  # сжатие путей
            parent[x], x = root, parent[x]
        return root

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    same_pairs = 0
    review_path = constants.DATA_DIR / "needs_review.csv"
    if not review_path.exists():
        print("ОШИБКА: нет data/needs_review.csv — сначала выполните python -m src.dedupe",
              file=sys.stderr)
        sys.exit(1)
    with open(review_path, encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            if (row.get("decision") or "").strip().lower() == "same":
                union(row["name_a"], row["name_b"])
                same_pairs += 1
    # алиасы решений ревью имён (итерация 15d): raw→canonical из
    # name_aliases.csv (пишет src.name_decisions --apply); PDF-формы, которых
    # нет на сайте, дают no-op, но фиксируют решение для будущих восстановлений
    aliases_path = constants.PROCESSED_DIR / "name_aliases.csv"
    alias_pairs = 0
    if aliases_path.exists():
        with open(aliases_path, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                raw = (row.get("raw_name") or "").strip()
                canon = (row.get("canonical_name") or "").strip()
                if raw and canon:
                    union(canonicalize(raw), canonicalize(canon))
                    alias_pairs += 1
    return find, same_pairs, alias_pairs


def load_events_rows() -> list[dict]:
    """Строки events.csv только страны EVENT_COUNTRY (решение 2026-12-28)."""
    events_path = constants.PROCESSED_DIR / "events.csv"
    if not events_path.exists():
        print("ОШИБКА: нет data/processed/events.csv — сначала выполните python -m src.fetch_events",
              file=sys.stderr)
        sys.exit(1)
    with open(events_path, encoding="utf-8", newline="") as fh:
        return [r for r in csv.DictReader(fh)
                if r.get("country") == constants.EVENT_COUNTRY]


def load_event_years() -> dict[str, str]:
    return {r["event_id"]: r["year"] for r in load_events_rows()}


def load_event_names() -> dict[str, str]:
    return {r["event_id"]: r["name"] for r in load_events_rows()}


def collect_events_by_person(find) -> tuple[dict, set, int]:
    """Имя личности → множества её мероприятий; плюс статистика масок.

    События ограничены выборкой EVENT_COUNTRY: participants-файлы и строки
    остальных стран в отчёт не попадают (даже если файл на диске ещё есть).
    """
    allowed = set(load_event_years())
    name_map_path = constants.PROCESSED_DIR / "name_map.csv"
    if not name_map_path.exists():
        print("ОШИБКА: нет name_map.csv — сначала выполните python -m src.dedupe",
              file=sys.stderr)
        sys.exit(1)
    with open(name_map_path, encoding="utf-8", newline="") as fh:
        canonical_of = {r["raw_name"]: r["canonical_name"] for r in csv.DictReader(fh)}

    events_by_person: dict[str, set] = defaultdict(set)
    masked_names: set[str] = set()
    events_with_masks: set[str] = set()
    unknown_names: set[str] = set()
    paths = sorted(glob.glob(str(constants.PROCESSED_DIR / "participants_*.csv")))
    if not paths:
        print("ОШИБКА: нет participants_*.csv — сначала выполните python -m src.run_all",
              file=sys.stderr)
        sys.exit(1)
    for path in paths:
        event_id = path.rsplit("participants_", 1)[1].removesuffix(".csv")
        if event_id not in allowed:
            continue
        with open(path, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                for field in ("competitor_name", "partner_name"):
                    name = (row.get(field) or "").strip()
                    if not name:
                        continue
                    if "*" in name:
                        masked_names.add(name)
                        events_with_masks.add(event_id)
                        continue
                    canonical = canonical_of.get(name)
                    if canonical is None:  # не должно случаться; не молча пропускаем
                        unknown_names.add(name)
                        continue
                    events_by_person[find(canonical)].add(event_id)
    if unknown_names:
        print(f"ПРЕДУПРЕЖДЕНИЕ: {len(unknown_names)} имён нет в name_map, "
              f"например: {sorted(unknown_names)[:5]}", file=sys.stderr)
    return events_by_person, events_with_masks, len(masked_names)


def main() -> int:
    find, same_pairs, alias_pairs = build_person_resolver()
    years_of = load_event_years()
    names_of = load_event_names()
    events_by_person, events_with_masks, masked_count = collect_events_by_person(find)

    events_per_year: dict[str, int] = defaultdict(int)
    for year in years_of.values():
        events_per_year[year] += 1

    persons_per_year: dict[str, set] = defaultdict(set)
    # Все мероприятия выборки обязательны в отчёте; у событий без конкурсов — 0.
    persons_per_event: dict[str, set] = {event_id: set() for event_id in years_of}
    for person, event_ids in events_by_person.items():
        for event_id in event_ids:
            persons_per_event[event_id].add(person)
            persons_per_year[years_of[event_id]].add(person)

    all_persons = set(events_by_person)
    overlaps = sorted(((len(evs), p) for p, evs in events_by_person.items()),
                      reverse=True)

    report_path = constants.PROCESSED_DIR / "report.csv"
    with open(report_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["section", "key", "value"])
        for year in sorted(events_per_year):
            writer.writerow(["events_per_year", year, events_per_year[year]])
        for year in sorted(persons_per_year):
            writer.writerow(["participants_per_year", year, len(persons_per_year[year])])
        for event_id in sorted(persons_per_event, key=lambda e: (years_of[e], e)):
            writer.writerow(["participants_per_event", event_id, len(persons_per_event[event_id])])
        for count, person in overlaps[:TOP_OVERLAPS]:
            writer.writerow(["top_overlaps", person, count])

    total_events = sum(events_per_year.values())
    print("=== Сводка (итерация 6) ===")
    print(f"Мероприятий WSDC ({constants.EVENT_COUNTRY}): {total_events} "
          f"({min(events_per_year)}–{max(events_per_year)})")
    print(f"Уникальных личностей: {len(all_persons)} "
          f"(слияний decision=same применено: {same_pairs} + алиасов: {alias_pairs})")
    print(f"Скрытых имён «***» не учитывалось: {masked_count} "
          f"(в {len(events_with_masks)} мероприятиях они встречаются)")
    print("\nГод → мероприятий → уникальных личностей:")
    for year in sorted(events_per_year):
        print(f"  {year}: {events_per_year[year]:>3} → {len(persons_per_year.get(year, ())):>5}")
    print(f"\nТоп-{min(TOP_OVERLAPS, len(overlaps))} самых «ездящих» (мероприятий всего):")
    for count, person in overlaps[:10]:
        print(f"  {person}: {count}")
    print(f"\nСохранено: {report_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())