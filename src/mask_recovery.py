"""Восстановление скрытых имён «*******» из PDF раундов (итерация 15b PLAN.md).

Запуск самостоятельно:
    python -m src.mask_recovery [--limit N]        # отчёт: что будет восстановлено
    python -m src.mask_recovery --write            # применить (CSV + name_map + audit)

Решение пользователя 2026-12-28: скрывать имена в JSON — irreducible для JSON,
но PDF раундов их показывают. Связка строка CSV ↔ строка PDF — по месту
(Результ. PDF == rank CSV), только ФИНАЛЫ (у отборов/полуфиналов в PDF нет
мест — Result = Callback/Alt). Стороны пары: competitor ↔ строка1 PDF,
partner ↔ строка2 (проверено на ~850 совпавших парах, 0 контрпримеров;
роль-колонка на позиционное соответствие не влияет).

Строгость (правило 5 AGENTS.md — не угадывать):
  - одна сторона маски, вторая открыта → имя берётся из PDF-строки, НЕ
    совпавшей с открытой стороной (method=pair_check); совпадений несколько
    или нет — строка остаётся masked (в отчёт);
  - обе стороны маски → восстанавливаем только при ЕДИНОСТВЕННОЙ строке PDF
    на этом месте (method=position); при ничьих мест — пропуск;
  - все восстановления — в data/processed/mask_recovery.csv (аудит);
    сырые JSON не изменяются; participants-CSV правятся атомарно.

ВНИМАНИЕ: повторный python -m src.fetch_participants/src.run_all ПЕРЕЗАПИШЕТ
participants-CSV из raw и сотрёт восстановления — затем повторный
--write этого модуля (как с enrich_events/fetch_events, PLAN.md итерация 8).
"""
from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter, defaultdict
from pathlib import Path

from src import constants
from src.dedupe import canonicalize
from src.pdf_match import compare_names, load_round_events, load_round_rows
from src.pdf_parse import iter_round_ids, parse_round

MASK = "*"
RECOVERY_CSV = constants.PROCESSED_DIR / "mask_recovery.csv"
RECOVERY_COLUMNS = ["event_id", "year", "round_id", "rank", "field",
                    "masked_value", "restored_name", "method", "round_title"]


def _place_index(parsed: dict) -> dict[int, list[dict]]:
    """place → записи главной таблицы PDF (несколько — ничья мест)."""
    index: dict[int, list[dict]] = defaultdict(list)
    for table in parsed["tables"]:
        if table["kind"] != "main":
            continue
        for record in table["rows"]:
            result = record.get("result") or {}
            place = result.get("place")
            if isinstance(place, int):
                index[place].append(record)
    return index


def collect_recoveries(round_ids: list[str] | None = None) -> tuple[list[dict], Counter]:
    """Восстановления по всем (или указанным) раундам + счётчики пропусков.

    Возвращает (recoveries, skipped): recoveries — строки для mask_recovery.csv;
    skipped — Counter причин, почему маска осталась маской.
    """
    mapping = load_round_events()
    recoveries: list[dict] = []
    skipped: Counter = Counter()
    targets = round_ids if round_ids is not None else iter_round_ids()
    parsed_cache: dict[str, dict] = {}
    for rid in targets:
        if rid not in mapping:
            skipped["раунд не в RU-выборке"] += 1
            continue
        event_id, year = mapping[rid]
        try:
            if rid not in parsed_cache:
                parsed_cache[rid] = parse_round(rid)
        except OSError as exc:
            skipped[f"ошибка чтения PDF: {exc}"] += 1
            continue
        parsed = parsed_cache[rid]
        rows = load_round_rows(event_id, rid)
        masked_rows = [row for row in rows
                       if MASK in (row.get("competitor_name") or "")
                       or MASK in (row.get("partner_name") or "")]
        if not masked_rows:
            continue
        if parsed["kind"] != "final":
            skipped[f"не финал ({parsed['kind']}):mask остаётся"] += len(masked_rows)
            continue
        places = _place_index(parsed)
        for row in masked_rows:
            rank_raw = (row.get("rank") or "").strip()
            if not rank_raw.isdigit():
                skipped["нет ранга в CSV"] += 1
                continue
            rank = int(rank_raw)
            candidates = places.get(rank, [])
            if not candidates:
                skipped["нет строки PDF на этом месте"] += 1
                continue
            comp = (row.get("competitor_name") or "").strip()
            part = (row.get("partner_name") or "").strip()
            comp_masked = MASK in comp
            part_masked = MASK in part
            if comp_masked and part_masked:
                if len(candidates) != 1:
                    skipped["обе маски, ничья мест в PDF"] += 1
                    continue
                record = candidates[0]
                leader = (record.get("leader") or "").strip()
                follower = (record.get("follower") or "").strip()
                if not leader or not follower or MASK in leader or MASK in follower:
                    skipped["обе маски, PDF сам маскирует"] += 1
                    continue
                recoveries.append(_recovery(event_id, year, rid, rank,
                                            "competitor_name", comp, leader,
                                            "position", parsed["title"]))
                recoveries.append(_recovery(event_id, year, rid, rank,
                                            "partner_name", part, follower,
                                            "position", parsed["title"]))
                continue
            open_field = "partner_name" if comp_masked else "competitor_name"
            open_name = part if comp_masked else comp
            field = "competitor_name" if comp_masked else "partner_name"
            masked_value = comp if comp_masked else part
            matches = []
            for record in candidates:
                leader = (record.get("leader") or "").strip()
                follower = (record.get("follower") or "").strip()
                if MASK in leader or MASK in follower:
                    continue
                other = follower if compare_names(leader, open_name) else \
                    (leader if compare_names(follower, open_name) else None)
                if other:
                    matches.append((record, other))
            if len(matches) != 1:
                skipped[f"одна маска: совпало строк PDF {len(matches)}"] += 1
                continue
            recoveries.append(_recovery(event_id, year, rid, rank, field,
                                        masked_value, matches[0][1],
                                        "pair_check", parsed["title"]))
    return recoveries, skipped


def _recovery(event_id: str, year: str, rid: str, rank: int, field: str,
              masked_value: str, restored: str, method: str,
              title: str) -> dict:
    return {"event_id": event_id, "year": year, "round_id": rid, "rank": rank,
            "field": field, "masked_value": masked_value,
            "restored_name": restored, "method": method, "round_title": title}


def print_report(recoveries: list[dict], skipped: Counter) -> None:
    by_method = Counter(r["method"] for r in recoveries)
    by_field = Counter(r["field"] for r in recoveries)
    by_year = Counter(r["year"] for r in recoveries)
    print(f"Восстановлений: {len(recoveries)} "
          f"(competitor_name: {by_field['competitor_name']}, "
          f"partner_name: {by_field['partner_name']})")
    print(f"Методы: {dict(by_method)}")
    print("По годам:", ", ".join(f"{y}: {n}" for y, n in sorted(by_year.items())))
    print("\nПримеры (до 10):")
    for rec in recoveries[:10]:
        print(f"  {rec['event_id']} раунд {rec['round_id']} место {rec['rank']} "
              f"{rec['field']}: {rec['masked_value']!r} → {rec['restored_name']!r} "
              f"({rec['method']})")
    if skipped:
        print("\nПропущено (маска осталась):")
        for reason, count in skipped.most_common():
            print(f"  {count:>5}  {reason}")


def apply_recoveries(recoveries: list[dict]) -> tuple[int, int]:
    """Правит participants-CSV и name_map.csv; возвращает (файлов, имён в name_map)."""
    if not recoveries:
        return 0, 0
    by_event: dict[str, list[dict]] = defaultdict(list)
    for rec in recoveries:
        by_event[rec["event_id"]].append(rec)

    patched_files = 0
    for event_id, event_recoveries in by_event.items():
        path = constants.PROCESSED_DIR / f"participants_{event_id}.csv"
        with open(path, encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            fieldnames = reader.fieldnames or []
            rows = list(reader)
        lookup: dict[tuple[str, str, str, str], dict] = {}
        for rec in event_recoveries:
            key = (rec["round_id"], str(rec["rank"]), rec["field"],
                   rec["masked_value"])
            lookup[key] = rec
        changed = 0
        for row in rows:
            # точное совпадение (round_id, rank, field, замаскированное значение)
            for field in ("competitor_name", "partner_name"):
                value = (row.get(field) or "").strip()
                if MASK not in value:
                    continue
                rec = lookup.get((row.get("round_id", ""),
                                  (row.get("rank") or "").strip(), field, value))
                if rec is not None:
                    row[field] = rec["restored_name"]
                    changed += 1
        if changed:
            tmp = path.with_suffix(".csv.tmp")
            with open(tmp, "w", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(rows)
            tmp.replace(path)
            patched_files += 1

    name_map_path = constants.PROCESSED_DIR / "name_map.csv"
    with open(name_map_path, encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        name_fields = reader.fieldnames or []
        name_rows = list(reader)
    known = {row["raw_name"] for row in name_rows}
    added = 0
    for rec in recoveries:
        name = rec["restored_name"].strip()
        if name in known:
            continue
        known.add(name)
        name_rows.append({"raw_name": name,
                          "canonical_name": canonicalize(name),
                          "events_count": "0", "placements_count": "0"})
        added += 1
    if added:
        tmp = name_map_path.with_suffix(".csv.tmp")
        with open(tmp, "w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=name_fields)
            writer.writeheader()
            writer.writerows(name_rows)
        tmp.replace(name_map_path)
    return patched_files, added


def write_recovery_csv(recoveries: list[dict]) -> None:
    with open(RECOVERY_CSV, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=RECOVERY_COLUMNS)
        writer.writeheader()
        writer.writerows(sorted(recoveries, key=lambda r: (r["year"],
                                                           r["event_id"],
                                                           r["round_id"],
                                                           str(r["rank"]))))


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Восстановление скрытых имён из PDF раундов (итерация 15b)")
    parser.add_argument("--limit", type=int, default=None,
                        help="обработать только N первых раундов (тест)")
    parser.add_argument("--write", action="store_true",
                        help="применить: participants-CSV + name_map.csv + "
                             "mask_recovery.csv (по умолчанию — только отчёт)")
    args = parser.parse_args()

    round_ids = iter_round_ids()
    if args.limit is not None:
        round_ids = round_ids[:args.limit]
    recoveries, skipped = collect_recoveries(round_ids)
    print_report(recoveries, skipped)

    if not args.write:
        print("\nРежим отчёта: файлы не изменены. Запись: --write")
        return 0
    patched, added = apply_recoveries(recoveries)
    write_recovery_csv(recoveries)
    print(f"\nПрименено: participants-CSV обновлено в {patched} файлах, "
          f"в name_map.csv добавлено {added} имён")
    print(f"Сохранено: {RECOVERY_CSV} ({len(recoveries)} строк)")
    return 0


if __name__ == "__main__":
    sys.exit(main())