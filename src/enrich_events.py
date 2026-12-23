"""Обогащение events.csv датами, локацией и страной (PLAN.md, итерация 8).

Запуск самостоятельно:
    python -m src.enrich_events            # то же, что --report (ничего не пишет)
    python -m src.enrich_events --report   # таблица событий + сводка по странам
    python -m src.enrich_events --write    # перезаписать data/processed/events.csv

Источник: data/raw/eventsarchive_loadyear/<год>.json (скачаны в итерации 2;
сетевых запросов нет). Новые колонки: start_date, end_date (ISO yyyy-mm-dd),
location (html.unescape), country (ISO alpha-2).

Страна определяется: constants.EVENT_COUNTRY_OVERRIDES (ручные решения) →
COUNTRY_TOKENS/COUNTRY_BOUNDARY_TOKENS. Если стран несколько или ни одной —
country НЕ угадывается: событие попадает в отчёт, при --write country остаётся
пустой и печатается явное предупреждение (AGENTS.md, правило 4).

Кросс-проверка: доля RU-участников события по participants_*.csv; подозрительные
комбинации (страна ≠ RU при >80% RU-участников и наоборот) — только в отчёт.

Валидация перед --write: число строк, счётчики по годам и старые колонки
(event_id, name, year, url) обязаны совпадать с текущим events.csv, иначе abort.
Запись атомарная: events.csv.tmp → rename.
"""
from __future__ import annotations

import argparse
import csv
import glob
import html
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from src import constants

BASE_COLUMNS = ["event_id", "name", "year", "url"]
NEW_COLUMNS = ["start_date", "end_date", "location", "country"]
ALL_COLUMNS = BASE_COLUMNS + NEW_COLUMNS

# Доли RU-участников для кросс-проверки страны события.
RU_SHARE_SUSPECT_HIGH = 0.8
RU_SHARE_SUSPECT_LOW = 0.2


def iso_date(value: str) -> str:
    """dd.mm.yyyy → yyyy-mm-dd; пусто/не разобрано → пустая строка."""
    value = (value or "").strip()
    if not value:
        return ""
    try:
        return datetime.strptime(value, "%d.%m.%Y").date().isoformat()
    except ValueError:
        return ""


def load_raw_wsdc_events() -> list[dict]:
    """WSDC-события из всех сырых архивов годов, в порядке fetch_events."""
    events: list[dict] = []
    paths = sorted(glob.glob(
        str(constants.RAW_DIR / constants.ENDPOINT_EVENTS_ARCHIVE / "*.json")))
    if not paths:
        print(f"ОШИБКА: нет сырых архивов в {constants.RAW_DIR / constants.ENDPOINT_EVENTS_ARCHIVE}"
              " — сначала выполните python -m src.fetch_events", file=sys.stderr)
        sys.exit(1)
    for path in paths:
        try:
            with open(path, encoding="utf-8") as fh:
                year_data = json.load(fh)
        except (ValueError, OSError) as exc:
            print(f"ОШИБКА: повреждённый кэш {path}: {exc}", file=sys.stderr)
            sys.exit(1)
        if not isinstance(year_data, list):
            print(f"ОШИБКА: {path} — ожидался массив событий", file=sys.stderr)
            sys.exit(1)
        for e in year_data:
            if constants.AFFILIATION_FILTER in e.get("affiliations", []):
                events.append(e)
    return events


def _boundary_match(text: str, token: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(token)}(?!\w)", text) is not None


def classify_country(event_id: object, location: str) -> tuple[str | None, str]:
    """Возвращает (country|None, статус): override/ok/multiple/unknown."""
    oid = str(event_id)
    if oid in constants.EVENT_COUNTRY_OVERRIDES:
        return constants.EVENT_COUNTRY_OVERRIDES[oid], "override"
    low = html.unescape(location or "").lower()
    countries: set[str] = set()
    for cc, tokens in constants.COUNTRY_TOKENS.items():
        if any(t in low for t in tokens):
            countries.add(cc)
    for cc, tokens in constants.COUNTRY_BOUNDARY_TOKENS.items():
        if any(_boundary_match(low, t) for t in tokens):
            countries.add(cc)
    if len(countries) == 1:
        return next(iter(countries)), "ok"
    if len(countries) > 1:
        return None, "multiple"
    return None, "unknown"


def ru_share_by_event() -> dict[str, float]:
    """Доля RU-участников (конкуренты) по каждому событию; маски '**' исключены."""
    counts: dict[str, Counter] = defaultdict(Counter)
    for path in sorted(glob.glob(str(constants.PROCESSED_DIR / "participants_*.csv"))):
        eid = path.rsplit("participants_", 1)[1].removesuffix(".csv")
        with open(path, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                cc = (row.get("competitor_country") or "").strip()
                if cc and cc != "**":
                    counts[eid][cc] += 1
    return {eid: c["RU"] / sum(c.values()) for eid, c in counts.items() if sum(c.values())}


def build_rows() -> tuple[list[dict], list[str]]:
    """Собирает обогащённые строки (год — из имени raw-архива); (rows, предупреждения)."""
    ru_share = ru_share_by_event()
    rows: list[dict] = []
    warnings: list[str] = []
    paths = sorted(glob.glob(
        str(constants.RAW_DIR / constants.ENDPOINT_EVENTS_ARCHIVE / "*.json")))
    for path in paths:
        year = Path(path).stem
        with open(path, encoding="utf-8") as fh:
            year_data = json.load(fh)
        for e in year_data:
            if constants.AFFILIATION_FILTER not in e.get("affiliations", []):
                continue
            eid = str(e["eventId"])
            location = html.unescape((e.get("location") or "").strip())
            country, status = classify_country(eid, location)
            if status in ("multiple", "unknown"):
                warnings.append(f"событие {eid} «{e.get('name', '')}» ({location!r}): "
                                f"страна не определена ({status}) — country останется пустой, "
                                f"уточните и добавьте в EVENT_COUNTRY_OVERRIDES")
            share = ru_share.get(eid)
            if share is not None and country:
                if country != "RU" and share > RU_SHARE_SUSPECT_HIGH:
                    warnings.append(f"событие {eid} «{e.get('name', '')}»: страна {country}, "
                                    f"но {share:.0%} участников — RU (подозрительно?)")
                if country == "RU" and share < RU_SHARE_SUSPECT_LOW:
                    warnings.append(f"событие {eid} «{e.get('name', '')}»: страна RU, "
                                    f"но RU-участников лишь {share:.0%} (подозрительно?)")
            rows.append({
                "event_id": e["eventId"],
                "name": e.get("name", ""),
                "year": year,
                "url": constants.BASE_URL + e.get("eventPage", ""),
                "start_date": iso_date(e.get("startDate", "")),
                "end_date": iso_date(e.get("endDate", "")),
                "location": location,
                "country": country or "",
            })
    return rows, warnings


def read_current_events() -> list[dict]:
    path = constants.PROCESSED_DIR / "events.csv"
    if not path.exists():
        print(f"ОШИБКА: нет {path}", file=sys.stderr)
        sys.exit(1)
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def validate(new_rows: list[dict]) -> list[str]:
    """Сверка с текущим events.csv; список проблем (пустой = всё хорошо)."""
    problems: list[str] = []
    current = read_current_events()
    old_cols = [c for c in BASE_COLUMNS if current and c in current[0]]
    if len(new_rows) != len(current):
        problems.append(f"число строк: было {len(current)}, стало {len(new_rows)}")
    cur_by_id = {r["event_id"]: r for r in current}
    new_by_id = {str(r["event_id"]): r for r in new_rows}
    if set(cur_by_id) != set(new_by_id):
        missing = sorted(set(cur_by_id) - set(new_by_id))[:5]
        extra = sorted(set(new_by_id) - set(cur_by_id))[:5]
        problems.append(f"состав event_id разошёлся: нет в новом {missing}, лишних {extra}")
    for eid, cur in cur_by_id.items():
        new = new_by_id.get(eid)
        if new is None:
            continue
        for col in old_cols:
            if str(cur.get(col, "")) != str(new.get(col, "")):
                problems.append(f"событие {eid}: колонка {col} изменилась "
                                f"({cur.get(col)!r} → {new.get(col)!r})")
    cur_years = Counter(r["year"] for r in current)
    new_years = Counter(str(r["year"]) for r in new_rows)
    if cur_years != new_years:
        problems.append(f"счётчики по годам: {dict(sorted(cur_years.items()))} → "
                        f"{dict(sorted(new_years.items()))}")
    return problems


def print_report(rows: list[dict], warnings: list[str]) -> None:
    print(f"{'id':>10} | {'год':^4} | {'str':^4} | название | локация")
    for r in sorted(rows, key=lambda x: (str(x["year"]), str(x["event_id"]))):
        print(f"{r['event_id']:>10} | {r['year']:^4} | {r['country'] or '??':^4} | "
              f"{str(r['name'])[:38]:38} | {r['location'][:44]}")
    by_country = Counter(r["country"] or "(пусто)" for r in rows)
    print("\n=== сводка по странам ===")
    for cc, n in by_country.most_common():
        print(f"  {cc}: {n}")
    no_date = sum(1 for r in rows if not r["start_date"])
    print(f"\nбез start_date: {no_date}")
    if warnings:
        print(f"\n=== предупреждения ({len(warnings)}) ===")
        for w in warnings:
            print("  -", w)
    else:
        print("\nпредупреждений нет")


def write_events_csv(rows: list[dict]) -> None:
    out_path = constants.PROCESSED_DIR / "events.csv"
    tmp_path = out_path.with_suffix(".csv.tmp")
    with open(tmp_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=ALL_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    tmp_path.replace(out_path)  # атомарная замена


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Обогатить events.csv датами, локацией и страной из raw-архивов годов")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--report", action="store_true",
                      help="только отчёт (режим по умолчанию)")
    mode.add_argument("--write", action="store_true",
                      help="перезаписать data/processed/events.csv (с валидацией)")
    args = parser.parse_args()

    rows, warnings = build_rows()
    if not rows:
        print("ОШИБКА: не удалось собрать ни одного WSDC-события из raw", file=sys.stderr)
        return 1

    print_report(rows, warnings)

    if not args.write:
        print("\nРежим отчёта: events.csv не изменён. Запись: --write")
        return 0

    problems = validate(rows)
    if problems:
        print("\nОШИБКА: валидация не пройдена, events.csv НЕ изменён:", file=sys.stderr)
        for p in problems:
            print("  -", p, file=sys.stderr)
        return 1
    write_events_csv(rows)
    empty_country = [r["event_id"] for r in rows if not r["country"]]
    print(f"\nСохранено: {constants.PROCESSED_DIR / 'events.csv'} ({len(rows)} строк, "
          f"колонки: {', '.join(ALL_COLUMNS)})")
    if empty_country:
        print(f"ПРЕДУПРЕЖДЕНИЕ: у событий без страны ({len(empty_country)}): {empty_country} — "
              "уточните и добавьте в EVENT_COUNTRY_OVERRIDES, затем повторите --write",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())