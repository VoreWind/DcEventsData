"""Группировка выпусков мероприятий в серии/франшизы (VIZ_SPEC.md, V-итерация 5).

Запуск самостоятельно:
    python -m src.event_groups            # отчёт (по умолчанию, ничего не пишет)
    python -m src.event_groups --review   # записать data/needs_review_events.csv
    python -m src.event_groups --write    # записать data/processed/event_groups.csv
                                          # и needs_review_events.csv

Источник: data/processed/events.csv; сетевых запросов нет. Пишет только
обработанные файлы и review-файл; витрина (viz/) читает результат.

Правила группировки (аудит 2026-12-22, пороги в constants):
  1. Точное совпадение нормализованного базового имени
     (html.unescape → lower → вычистить годы 20xx/'xx → пунктуацию → цифры)
     — method=exact. Если у одного базового имени события разных стран —
     НЕ угадываем: делим по странам и отправляем в review.
  2. Нечёткое сходство ≥ EVENT_FUZZY_THRESHOLD в пределах одной страны —
     method=fuzzy (авто; примеры: «Saint Petersburg WCS Nights» ↔ «St.
     Petersburg WCS Nights», 0.941).
  3. Спорное — в data/needs_review_events.csv: same-country в полосе
     [EVENT_REVIEW_FLOOR, EVENT_FUZZY_THRESHOLD), cross-script транслит ≥
     EVENT_REVIEW_TRANSLIT, cross-country ≥ порога. Колонка recommendation —
     рекомендация из аудита (constants.EVENT_REVIEW_RECOMMENDATIONS),
     decision — решение человека (same/different; пусто = не объединять).
  4. decision=same из review-файла → method=review (union-find по базам).

Перезапуски сохраняют решения в review-файле (ключ — отсортированная пара
event_id, как в dedupe.py); старые строки не теряются даже если пара уже
объединена иновым путём.
"""
from __future__ import annotations

import argparse
import csv
import difflib
import html
import re
import sys
from collections import defaultdict

from src import constants
from src.dedupe import transliterate

EVENTS_CSV = constants.PROCESSED_DIR / "events.csv"
REVIEW_CSV = constants.DATA_DIR / "needs_review_events.csv"
GROUPS_CSV = constants.PROCESSED_DIR / "event_groups.csv"

REVIEW_COLUMNS = ["event_a_id", "name_a", "years_a", "location_a",
                  "event_b_id", "name_b", "years_b", "location_b",
                  "reason", "ratio", "recommendation", "decision"]


def base_name(name: str) -> str:
    """Нормализованное базовое имя события (аудит шага 1, 2026-12-22)."""
    n = html.unescape(name or "").lower()
    n = re.sub(r"\b(19|20)\d{2}\b", " ", n)
    n = re.sub(r"'\d{2}", " ", n)
    n = re.sub(r"[^\w\s]", " ", n, flags=re.UNICODE)
    n = re.sub(r"\d+", " ", n)
    return re.sub(r"\s+", " ", n).strip()


def _has_cyrillic(s: str) -> bool:
    return any("\u0400" <= ch <= "\u04ff" for ch in s)


def _translit_ratio(a: str, b: str) -> float:
    """Сходство кириллица↔латиница через TRANSLIT_RU (максимум двух вариантов)."""
    cyr, lat = (a, b) if _has_cyrillic(a) else (b, a)
    return max(difflib.SequenceMatcher(None, transliterate(cyr), lat).ratio(),
               difflib.SequenceMatcher(None, transliterate(cyr), transliterate(lat)).ratio())


def _eff_ratio(a: str, b: str) -> float:
    """Сходство имён: обычное ratio; для cross-script — максимум с транслитом."""
    if _has_cyrillic(a) == _has_cyrillic(b):
        return difflib.SequenceMatcher(None, a, b).ratio()
    return max(difflib.SequenceMatcher(None, a, b).ratio(), _translit_ratio(a, b))


def load_events() -> list[dict]:
    if not EVENTS_CSV.exists():
        print(f"ОШИБКА: нет {EVENTS_CSV} — сначала выполните: python -m src.fetch_events "
              "и python -m src.enrich_events --write", file=sys.stderr)
        sys.exit(1)
    with open(EVENTS_CSV, encoding="utf-8", newline="") as fh:
        # Выборка только страны EVENT_COUNTRY (решение пользователя
        # 2026-12-28): серии собираются по российским мероприятиям; решения
        # в review-файле про события других стран просто не применяются.
        rows = [r for r in csv.DictReader(fh)
                if r.get("country") == constants.EVENT_COUNTRY]
    events = []
    for r in rows:
        events.append({
            "event_id": r["event_id"],
            "name": html.unescape(r["name"]),
            "year": int(r["year"]),
            "start_date": r["start_date"],
            "location": html.unescape(r["location"]),
            "country": r["country"],
            "base": base_name(r["name"]),
        })
    if not events:
        print(f"ОШИБКА: {EVENTS_CSV} пуст", file=sys.stderr)
        sys.exit(1)
    return events


def representative(evs: list[dict]) -> dict:
    """Представитель кластера — самый ранний выпуск (год, дата, id)."""
    return min(evs, key=lambda e: (e["year"], e["start_date"], e["event_id"]))


def years_str(evs: list[dict]) -> str:
    """Годы кластера сжатым диапазоном: '2017–2025, 2026'."""
    ys = sorted({e["year"] for e in evs})
    parts = []
    start = prev = ys[0]
    for y in ys[1:]:
        if y == prev + 1:
            prev = y
            continue
        parts.append((start, prev))
        start = prev = y
    parts.append((start, prev))
    return ", ".join(str(a) if a == b else f"{a}–{b}" for a, b in parts)


class _UnionFind:
    def __init__(self):
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.parent.setdefault(x, x)
        root = x
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[x] != root:
            self.parent[x], x = root, self.parent[x]
        return root

    def union(self, a: str, b: str) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        self.parent[ra] = rb
        return True


def build(events: list[dict]):
    """Собирает кластеры базовых имён.

    Возвращает (info, uf, methods, review_pairs, auto_links):
      info[key] = {"events": [...], "countries": set, "base": str}
      uf — union-find по ключам; methods[key] — множества методов склейки;
      review_pairs — candidate-пары до применения решений;
      auto_links — авто-fuzzy связи (eff, key_a, key_b).
    """
    by_base: dict[str, list[dict]] = defaultdict(list)
    for e in events:
        by_base[e["base"]].append(e)

    # Ключи кластеров; смешанные страны у одного базового имени — делим по
    # странам и добавляем review-пары (не угадываем; в данных пока 0 таких).
    key_of_event: dict[str, str] = {}
    keys: list[str] = []
    mixed_split_pairs: list[tuple[str, str]] = []
    for base in sorted(by_base):
        evs = by_base[base]
        countries = sorted({e["country"] for e in evs})
        if len(countries) <= 1:
            key_of_event.update({e["event_id"]: base for e in evs})
            keys.append(base)
            continue
        subs = [f"{base} [{c}]" for c in countries]
        for c, sub in zip(countries, subs):
            key_of_event.update({e["event_id"]: sub for e in evs if e["country"] == c})
            keys.append(sub)
        for i in range(len(subs)):
            for j in range(i + 1, len(subs)):
                mixed_split_pairs.append((subs[i], subs[j]))

    info: dict[str, dict] = {}
    for key in keys:
        evs = [e for e in events if key_of_event[e["event_id"]] == key]
        info[key] = {"events": evs, "countries": {e["country"] for e in evs},
                     "base": key.split(" [")[0]}

    uf = _UnionFind()
    methods: dict[str, set] = {k: set() for k in keys}
    for k in keys:
        uf.find(k)

    # 2. Авто-fuzzy: ≥ порога и пересечение стран.
    auto_links = []
    for i in range(len(keys)):
        for j in range(i + 1, len(keys)):
            a, b = keys[i], keys[j]
            pa, pb = info[a]["base"], info[b]["base"]
            eff = _eff_ratio(pa, pb)
            if (eff >= constants.EVENT_FUZZY_THRESHOLD
                    and info[a]["countries"] & info[b]["countries"]):
                if uf.union(a, b):
                    methods[uf.find(a)] |= methods[a] | methods[b] | {"fuzzy"}
                    auto_links.append((eff, a, b))

    # 3. Review-кандидаты между РАЗНЫМИ текущими кластерами.
    split_set = {frozenset(p) for p in mixed_split_pairs}
    review_pairs = []
    for i in range(len(keys)):
        for j in range(i + 1, len(keys)):
            a, b = keys[i], keys[j]
            if uf.find(a) == uf.find(b):
                continue
            pa, pb = info[a]["base"], info[b]["base"]
            eff = _eff_ratio(pa, pb)
            same_country = bool(info[a]["countries"] & info[b]["countries"])
            reasons = []
            if same_country and eff >= constants.EVENT_REVIEW_FLOOR:
                reasons.append("fuzzy_same_country")
            if _has_cyrillic(pa) != _has_cyrillic(pb) and _translit_ratio(pa, pb) >= constants.EVENT_REVIEW_TRANSLIT:
                reasons.append("translit")
            if not same_country and eff >= constants.EVENT_FUZZY_THRESHOLD:
                reasons.append("fuzzy_cross_country")
            if frozenset((a, b)) in split_set:
                reasons.append("exact_mixed_country")
            if not reasons:
                continue
            key = tuple(sorted((pa, pb)))
            recommendation = constants.EVENT_REVIEW_RECOMMENDATIONS.get(
                key, "different" if not same_country else "?")
            review_pairs.append({"key_a": a, "key_b": b,
                                 "reason": "+".join(reasons),
                                 "ratio": round(eff, 3),
                                 "recommendation": recommendation})

    # Ручные подсказки (constants.EVENT_REVIEW_MANUAL_HINTS): пары, которые
    # не ловятся порогами, но очевидно относятся к одной серии.
    key_by_base: dict[str, str] = {}
    for k in keys:
        key_by_base.setdefault(info[k]["base"], k)
    existing = {frozenset((p["key_a"], p["key_b"])) for p in review_pairs}
    for (base_a, base_b), rec in sorted(constants.EVENT_REVIEW_MANUAL_HINTS.items()):
        ka, kb = key_by_base.get(base_a), key_by_base.get(base_b)
        if ka is None or kb is None or ka == kb:
            continue
        if uf.find(ka) == uf.find(kb) or frozenset((ka, kb)) in existing:
            continue
        review_pairs.append({"key_a": ka, "key_b": kb, "reason": "manual_hint",
                             "ratio": round(_eff_ratio(base_a, base_b), 3),
                             "recommendation": rec})

    return info, uf, methods, review_pairs, auto_links


def apply_approved_decisions(info, uf, methods, rows: list[dict], warnings: list[str]):
    """Применяет decision=same из review-строк (по id событий → кластеры баз)."""
    id_to_key = {}
    for key, meta in info.items():
        for e in meta["events"]:
            id_to_key[e["event_id"]] = key
    applied = 0
    for row in rows:
        if (row.get("decision") or "").strip().lower() != "same":
            continue
        ka = id_to_key.get(row["event_a_id"])
        kb = id_to_key.get(row["event_b_id"])
        if ka is None or kb is None:
            warnings.append(f"review-пара {row['event_a_id']}↔{row['event_b_id']}: "
                            "событий нет в выборке (другая страна или их нет в "
                            "events.csv) — решение пропущено")
            continue
        ra, rb = uf.find(ka), uf.find(kb)
        if ra != rb:
            uf.union(ka, kb)
            methods[uf.find(ka)] |= methods[ra] | methods[rb] | {"review"}
            applied += 1
    return applied


def load_old_decisions() -> dict[tuple, str]:
    old: dict[tuple, str] = {}
    if not REVIEW_CSV.exists():
        return old
    with open(REVIEW_CSV, encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            key = tuple(sorted((row.get("event_a_id", ""), row.get("event_b_id", ""))))
            decision = (row.get("decision") or "").strip().lower()
            if decision in ("same", "different"):
                old[key] = decision
    return old


def build_review_rows(info, review_pairs, old_decisions) -> list[dict]:
    """Строки review-файла: сохранённые старые пары + новые кандидаты."""
    def key_to_row(key_a: str, key_b: str, reason: str, ratio: float,
                   recommendation: str, decision: str) -> dict:
        rep_a = representative(info[key_a]["events"])
        rep_b = representative(info[key_b]["events"])
        return {
            "event_a_id": rep_a["event_id"], "name_a": rep_a["name"],
            "years_a": years_str(info[key_a]["events"]), "location_a": rep_a["location"],
            "event_b_id": rep_b["event_id"], "name_b": rep_b["name"],
            "years_b": years_str(info[key_b]["events"]), "location_b": rep_b["location"],
            "reason": reason, "ratio": f"{ratio:.3f}",
            "recommendation": recommendation, "decision": decision,
        }

    rows_by_key: dict[tuple, dict] = {}
    # Сначала старые сохранённые строки (решения и данные как были).
    if REVIEW_CSV.exists():
        with open(REVIEW_CSV, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                key = tuple(sorted((row.get("event_a_id", ""), row.get("event_b_id", ""))))
                rows_by_key[key] = {c: row.get(c, "") for c in REVIEW_COLUMNS}
    # Новые кандидаты: подставляем сохранённое решение, если пара уже была.
    for pair in review_pairs:
        a, b = pair["key_a"], pair["key_b"]
        rep_a = representative(info[a]["events"])
        rep_b = representative(info[b]["events"])
        key = tuple(sorted((rep_a["event_id"], rep_b["event_id"])))
        if key in rows_by_key:
            continue  # пара уже в файле — не дублируем
        rows_by_key[key] = key_to_row(a, b, pair["reason"], pair["ratio"],
                                      pair["recommendation"],
                                      old_decisions.get(key, ""))
    return sorted(rows_by_key.values(), key=lambda r: (r["name_a"], r["name_b"]))


def build_group_rows(info, uf, methods) -> list[dict]:
    clusters: dict[str, list[str]] = defaultdict(list)
    for key in info:
        clusters[uf.find(key)].append(key)
    rows = []
    for root, cluster_keys in clusters.items():
        all_events = [e for k in cluster_keys for e in info[k]["events"]]
        # group_key — базовое имя самого раннего выпуска кластера (читаемый стабильный ключ)
        earliest_key = min(
            cluster_keys,
            key=lambda k: min((e["year"], e["start_date"], e["event_id"])
                              for e in info[k]["events"]))
        group_key = info[earliest_key]["base"]
        method = "exact" if len(cluster_keys) == 1 else "+".join(sorted(methods[root]))
        for e in sorted(all_events, key=lambda e: (e["year"], e["event_id"])):
            rows.append({"event_id": e["event_id"], "group_key": group_key,
                         "year": e["year"], "method": method})
    return rows


def write_review_csv(rows: list[dict]) -> None:
    REVIEW_CSV.parent.mkdir(parents=True, exist_ok=True)
    with open(REVIEW_CSV, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=REVIEW_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def write_groups_csv(rows: list[dict]) -> None:
    GROUPS_CSV.parent.mkdir(parents=True, exist_ok=True)
    with open(GROUPS_CSV, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["event_id", "group_key", "year", "method"])
        writer.writeheader()
        writer.writerows(rows)


def print_report(events, info, uf, methods, review_rows, auto_links,
                 group_rows, warnings) -> None:
    clusters: dict[str, list[str]] = defaultdict(list)
    for key in info:
        clusters[uf.find(key)].append(key)
    multi = {root: ks for root, ks in clusters.items() if len(ks) > 1 or
             len(info[ks[0]]["events"]) > 1}
    covered = sum(len(info[k]["events"]) for ks in multi.values() for k in ks)
    print(f"Событий: {len(events)} | кластеров ≥2 выпусков: {len(multi)} "
          f"(покрыто {covered} событий) | одиночек: {len(events) - covered}")
    print(f"\n=== Авто-fuzzy связи (≥{constants.EVENT_FUZZY_THRESHOLD}, одна страна) ===")
    for eff, a, b in sorted(auto_links, reverse=True):
        print(f"  {eff:.3f}  {a!r} ↔ {b!r}")
    print(f"\n=== Review-пары ({len(review_rows)}) — decision заполняет человек ===")
    for r in review_rows:
        decision = (r.get("decision") or "").strip() or "(пусто)"
        print(f"  {r['ratio']} | {r['years_a'] or '?'} {r['name_a'][:38]!r}"
              f" ↔ {r['years_b'] or '?'} {r['name_b'][:38]!r}")
        print(f"        reason={r['reason']} | rec={r['recommendation']} | decision={decision}")
    print(f"\n=== Кластеры ≥2 (после применённых решений) ===")
    by_group: dict[str, list[dict]] = defaultdict(list)
    for row in group_rows:
        by_group[row["group_key"]].append(row)
    big = [(g, rs) for g, rs in by_group.items() if len(rs) > 1]
    for g, rs in sorted(big, key=lambda x: -len(x[1])):
        years = sorted({r["year"] for r in rs})
        methods_used = sorted({r["method"] for r in rs})
        print(f"  {g!r}: {len(rs)} выпусков, годы {years[0]}–{years[-1]}, method={'+'.join(methods_used)}")
    if warnings:
        print("\n=== ПРЕДУПРЕЖДЕНИЯ ===")
        for w in warnings:
            print("  -", w)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Группировка выпусков мероприятий в серии (отчёт / review-файл / группы)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--report", action="store_true", help="только отчёт (режим по умолчанию)")
    mode.add_argument("--review", action="store_true",
                      help="записать data/needs_review_events.csv (решения сохраняются)")
    mode.add_argument("--write", action="store_true",
                      help="записать data/processed/event_groups.csv и review-файл")
    args = parser.parse_args()

    events = load_events()
    info, uf, methods, review_pairs, auto_links = build(events)
    old_decisions = load_old_decisions()
    review_rows = build_review_rows(info, review_pairs, old_decisions)
    warnings: list[str] = []
    applied = apply_approved_decisions(info, uf, methods, review_rows, warnings)
    group_rows = build_group_rows(info, uf, methods)

    # Валидация: каждое событие ровно в одной группе.
    ids = [r["event_id"] for r in group_rows]
    if len(ids) != len(set(ids)) or len(ids) != len(events):
        print(f"ОШИБКА: валидация групп не пройдена ({len(ids)} строк при {len(events)} событиях)",
              file=sys.stderr)
        return 1

    if args.review or args.write:
        write_review_csv(review_rows)
        print(f"Сохранено: {REVIEW_CSV} ({len(review_rows)} пар, "
              f"решений same/different: {sum(1 for r in review_rows if (r['decision'] or '').strip())})")
    if args.write:
        write_groups_csv(group_rows)
        clusters_count = len({r["group_key"] for r in group_rows})
        multi_count = sum(1 for g in {r["group_key"] for r in group_rows}
                          if sum(1 for r in group_rows if r["group_key"] == g) > 1)
        print(f"Сохранено: {GROUPS_CSV} ({len(group_rows)} строк, "
              f"{clusters_count} групп, из них ≥2 выпусков: {multi_count})")
    if not (args.review or args.write):
        print_report(events, info, uf, methods, review_rows, auto_links, group_rows, warnings)
        print("\nРежим отчёта: файлы не записаны. Запись: --review или --write")
    else:
        print_report(events, info, uf, methods, review_rows, auto_links, group_rows, warnings)
    return 0


if __name__ == "__main__":
    sys.exit(main())