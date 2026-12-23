"""Нормализация городов: единая функция + кандидаты на объединение (итерация 10 PLAN.md).

Запуск самостоятельно:
    python -m src.city_normalize              # аудит (ничего не пишет)
    python -m src.city_normalize --review     # + data/needs_review_cities.csv
    python -m src.city_normalize --map        # + data/processed/city_map.csv (после решений)

Входы:
  - data/processed/participants_*.csv (competitor_city, partner_city)

Выходы:
  - data/needs_review_cities.csv — пары-кандидаты с рекомендацией и колонкой
    decision (решения человека; при перегенерации НЕ затираются)
  - data/processed/city_map.csv — только после --map и решений same:
    raw_city, city_key, city_canonical, events_count, mentions_count

Правила (детерминированные; константы — в src/constants.py):
  normalize_city: пробелы → «до первой запятой» → снятие «г.» → CITY_ALIASES →
    casefold-склейка написаний (pick_display: «москва»/«Москва» → самое частое
    написание в данных). Пусто и маскировки «***»/«**» → "" (неизвестно).
  Аудит и кандидаты работают по ОТОБРАЖАЕМЫМ именам (после склейки регистра),
  поэтому чистые варианты регистра в review не попадают — они склеены
  автоматически и решения человека не требуют.

Кандидаты на объединение:
    bracket_region     «Brisbane (QLD)» ↔ «Brisbane» (в скобках НЕ город) → same
    bracket_inner_city «Rubi (Barcelona)» ↔ «Barcelona» (в скобках город:
                       пригород или сам город?) → ?
    admin_prefix       «город Казань» ↔ «Казань» → same
    region_tail        «Sydney» ↔ «Sydney NSW» (хвост — код региона 2–4 заглавных) → same
    name_tail          «Seoul» ↔ «Seoulteugbyeolsi», «Brisbane» ↔ «Brisbane City»
                       (хвост — слово) → ? (район/тот же город/другое место)
"""
from __future__ import annotations

import argparse
import csv
import glob
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from src import constants

MASK_MARKER = "*"
_BRACKET_RE = re.compile(r"\(([^)]*)\)")
_ADMIN_PREFIX_RE = re.compile(
    r"^(?:" + "|".join(re.escape(p) for p in constants.CITY_ADMIN_PREFIXES) + r")\s+",
    re.IGNORECASE)
_REGION_TAIL_RE = re.compile(r"[A-ZА-Я]{2,4}|[A-ZА-Я][a-zа-я]")
_MIN_TAIL_MENTIONS = 2
_REVIEW_CSV = constants.DATA_DIR / "needs_review_cities.csv"
_MAP_CSV = constants.PROCESSED_DIR / "city_map.csv"

_CITY_COLUMNS = ("competitor_city", "partner_city")
_REVIEW_FIELDS = ("city_a", "city_b", "base_city", "mentions_a", "events_a", "mentions_b",
                  "events_b", "reason", "recommendation", "decision")


def normalize_city(raw: str, city_display=None, city_map=None) -> str:
    """Нормализация города (единая для viz и CLI).

    Пустое значение и маскировка («**», «*******») → "" (город неизвестен).
    city_display — casefold-ключ → отображаемое имя (самое частое написание);
    city_map — casefold-ключ → каноническое имя из data/processed/city_map.csv
    (решения decision=same в data/needs_review_cities.csv); без аргументов
    поведение прежнее (только CITY_ALIASES).
    """
    city = re.sub(r"\s+", " ", (raw or "").strip())
    if not city or MASK_MARKER in city:
        return ""
    if "," in city:
        city = city.split(",", 1)[0].strip()
    city = re.sub(r"^г\.\s*", "", city)
    city = constants.CITY_ALIASES.get(city.casefold(), city)
    if city_display:
        city = city_display.get(city.casefold(), city)
    if city_map:
        city = city_map.get(city.casefold(), city)
    return city


def pick_display(variants: Counter) -> str:
    """Отображаемое имя из написаний одного города: самое частое.

    Тай-брейк при равных частотах: сначала вариант НЕ целиком заглавный
    («Rubi (Barcelona)», а не «RUBI (BARCELONA)»), затем — по алфавиту.
    """
    return min(variants, key=lambda c: (-variants[c], c.isupper(), c))


def bracket_inner(city: str) -> str:
    """Последнее содержимое скобок («Brisbane (QLD)» → «QLD»)."""
    matches = _BRACKET_RE.findall(city or "")
    return matches[-1].strip() if matches else ""


def strip_bracket(city: str) -> str:
    """Город без скобочных вставок («Brisbane (QLD)» → «Brisbane»)."""
    return re.sub(r"\s+", " ", _BRACKET_RE.sub(" ", city or "")).strip(" ,—-")


def strip_admin(city: str) -> str:
    """Город без административного префикса («город Казань» → «Казань»)."""
    return re.sub(r"\s+", " ", _ADMIN_PREFIX_RE.sub("", city or "")).strip(" ,—-")


def city_base(city: str) -> str:
    """Базовое имя города: без скобок и административного префикса."""
    return strip_admin(strip_bracket(city))


def build_city_display(raw_counts: Counter) -> dict[str, str]:
    """casefold-ключ города → отображаемое имя (самое частое написание)."""
    counts: dict[str, Counter] = defaultdict(Counter)
    for city, mentions in raw_counts.items():
        counts[city.casefold()][city] += mentions
    return {key: pick_display(variants) for key, variants in counts.items()}


def load_city_stats() -> dict[str, dict]:
    """Отображаемый город → {"mentions": строк, "events": мероприятий, "variants": [...]}.

    Написания, различающиеся только регистром, уже склеены (см. build_city_display) —
    в stats один ключ на город,mentions и events просуммированы по написаниям.
    """
    paths = sorted(glob.glob(str(constants.PROCESSED_DIR / "participants_*.csv")))
    if not paths:
        print(f"ОШИБКА: нет participants_*.csv в {constants.PROCESSED_DIR}", file=sys.stderr)
        sys.exit(1)
    raw: dict[str, dict] = defaultdict(lambda: {"mentions": 0, "events": set()})
    for path in paths:
        event_id = Path(path).name[len("participants_"):-len(".csv")]
        with open(path, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                for field in _CITY_COLUMNS:
                    city = normalize_city(row.get(field) or "")
                    if city:
                        raw[city]["mentions"] += 1
                        raw[city]["events"].add(event_id)
    display = build_city_display(Counter({c: s["mentions"] for c, s in raw.items()}))
    stats: dict[str, dict] = {}
    for key, name in display.items():
        members = [c for c in raw if c.casefold() == key]
        events: set[str] = set()
        for member in members:
            events |= raw[member]["events"]
        stats[name] = {"mentions": sum(raw[m]["mentions"] for m in members),
                       "events": len(events),
                       "variants": sorted(members, key=lambda c: (-raw[c]["mentions"], c))}
    return stats


def _pair_reason(city: str, known: set[str]) -> tuple[str, str] | None:
    """(другой город, reason) по скобкам/админ-префиксу, либо None.

    Приоритет у базового имени («Brisbane (QLD)» → «Brisbane» — уточнение региона),
    содержимое скобок проверяется только если базы нет среди известных городов
    («Rubi (Barcelona)» → «Barcelona» — пригород или сам город, решает человек).
    """
    known_cf = {c.casefold(): c for c in known}
    base_cf = city_base(city).casefold()
    if base_cf in known_cf and base_cf != city.casefold():
        reason = "bracket_region" if _BRACKET_RE.search(city) else "admin_prefix"
        return known_cf[base_cf], reason
    inner = bracket_inner(city)
    if inner and inner.casefold() in known_cf and inner.casefold() != city.casefold():
        return known_cf[inner.casefold()], "bracket_inner_city"
    return None


def build_candidates(stats: dict[str, dict]) -> list[dict]:
    """Пары-кандидаты на объединение по отображаемым именам."""
    known = set(stats)
    rows: list[tuple[str, str, str, str]] = []

    for city in sorted(known):
        found = _pair_reason(city, known)
        if found:
            other, reason = found
            rec = "?" if reason == "bracket_inner_city" else "same"
            rows.append((*sorted((city, other)), reason, rec))

    names = sorted(known, key=lambda c: (len(c), c))
    for short in names:
        if len(short) < constants.CITY_PREFIX_MIN_LEN:
            continue
        for long_name in names:
            if long_name == short or len(long_name) < 6:
                continue
            if not long_name.casefold().startswith(short.casefold()):
                continue
            tail = long_name[len(short):].strip(" ,—-")
            if not tail:
                continue
            if stats[long_name]["mentions"] < _MIN_TAIL_MENTIONS:
                continue  # одиночные написания — шум, не тащим в review
            reason = "region_tail" if _REGION_TAIL_RE.fullmatch(tail) else "name_tail"
            rec = "same" if reason == "region_tail" else "?"
            rows.append((*sorted((short, long_name)), reason, rec))

    seen: dict[tuple[str, str], tuple[str, str]] = {}
    for a, b, reason, rec in rows:
        if a == b:
            continue
        pair = (a, b)
        old = seen.get(pair)
        # при пересечении правил приоритет у уверенной рекомендации same
        if old is None or (old[1] != "same" and rec == "same"):
            seen[pair] = (reason, rec)
    return [{"city_a": a, "city_b": b, "reason": reason, "recommendation": rec}
            for (a, b), (reason, rec) in seen.items()]


def load_old_decisions() -> dict[tuple[str, str], str]:
    """Сохранённые решения человека: пара (a, b) → decision (при перегенерации)."""
    decisions: dict[tuple[str, str], str] = {}
    if not _REVIEW_CSV.exists():
        return decisions
    with open(_REVIEW_CSV, encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            decision = (row.get("decision") or "").strip().lower()
            if decision:
                decisions[tuple(sorted((row["city_a"], row["city_b"])))] = decision
    return decisions


def write_review_csv(candidates: list[dict], stats: dict[str, dict],
                     old_decisions: dict[tuple[str, str], str]) -> int:
    """Записать data/needs_review_cities.csv; вернуть число нерешённых пар."""
    _REVIEW_CSV.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for cand in candidates:
        a, b = cand["city_a"], cand["city_b"]
        main = max((a, b), key=lambda c: stats.get(c, {}).get("mentions", 0))
        rows.append({
            "city_a": a, "city_b": b, "base_city": city_base(main),
            "mentions_a": stats.get(a, {}).get("mentions", 0),
            "events_a": stats.get(a, {}).get("events", 0),
            "mentions_b": stats.get(b, {}).get("mentions", 0),
            "events_b": stats.get(b, {}).get("events", 0),
            "reason": cand["reason"], "recommendation": cand["recommendation"],
            "decision": old_decisions.get((a, b), ""),
        })
    rows.sort(key=lambda r: (-(r["mentions_a"] + r["mentions_b"]), r["city_a"], r["city_b"]))
    with open(_REVIEW_CSV, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(_REVIEW_FIELDS))
        writer.writeheader()
        writer.writerows(rows)
    return sum(1 for r in rows if not r["decision"])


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

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[ra] = rb


def build_city_map(stats: dict[str, dict]) -> dict[str, str]:
    """Отображаемый город → каноническое имя по решениям decision=same."""
    uf = _UnionFind()
    if not _REVIEW_CSV.exists():
        return {}
    with open(_REVIEW_CSV, encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            if (row.get("decision") or "").strip().lower() == "same":
                uf.union(row["city_a"], row["city_b"])
    groups: dict[str, list[str]] = defaultdict(list)
    for city in stats:
        groups[uf.find(city)].append(city)
    city_map: dict[str, str] = {}
    for members in groups.values():
        canonical = pick_display(Counter({c: stats[c]["mentions"] for c in members}))
        for city in members:
            city_map[city] = canonical
    return city_map


def write_map_csv(city_map: dict[str, str], stats: dict[str, dict]) -> None:
    """Записать data/processed/city_map.csv (только города, вошедшие в same-группы)."""
    _MAP_CSV.parent.mkdir(parents=True, exist_ok=True)
    rows = [{"raw_city": city, "city_key": city.casefold(), "city_canonical": canonical,
             "events_count": stats[city]["events"], "mentions_count": stats[city]["mentions"]}
            for city, canonical in sorted(city_map.items()) if canonical != city]
    with open(_MAP_CSV, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["raw_city", "city_key", "city_canonical",
                                                "events_count", "mentions_count"])
        writer.writeheader()
        writer.writerows(rows)


def print_report(stats: dict[str, dict], candidates: list[dict]) -> None:
    """Краткая текстовая сводка аудита."""
    total_mentions = sum(s["mentions"] for s in stats.values())
    merged = {c: s for c, s in stats.items() if len(s["variants"]) > 1}
    print("=== Аудит городов (итерация 10) ===")
    print(f"Городов (после склейки регистра): {len(stats)}; упоминаний: {total_mentions}")
    print(f"Склеено написаний регистра: {len(merged)} групп, "
          f"{sum(len(s['variants']) - 1 for s in merged.values())} лишних написаний")
    with_brackets = [c for c in stats if _BRACKET_RE.search(c)]
    with_admin = [c for c in stats if _ADMIN_PREFIX_RE.match(c)]
    print(f"Со скобочными вставками: {len(with_brackets)}; с админ-префиксом: {len(with_admin)}")
    print(f"Кандидатов на объединение (решает человек): {len(candidates)}")
    for cand in sorted(candidates, key=lambda c: -(stats.get(c["city_a"], {}).get("mentions", 0)
                                                   + stats.get(c["city_b"], {}).get("mentions", 0)))[:15]:
        a, b = cand["city_a"], cand["city_b"]
        print(f"  {a} ({stats.get(a, {}).get('mentions', 0)}) ↔ "
              f"{b} ({stats.get(b, {}).get('mentions', 0)})  "
              f"[{cand['reason']} rec={cand['recommendation']}]")
    if _REVIEW_CSV.exists():
        with open(_REVIEW_CSV, encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
        undecided = sum(1 for r in rows if not (r.get("decision") or "").strip())
        print(f"\nРевью-файл: {_REVIEW_CSV} — пар {len(rows)}, без решения: {undecided}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Кандидаты на объединение городов: аудит, review-файл, city_map.csv")
    parser.add_argument("--review", action="store_true",
                        help="записать data/needs_review_cities.csv (решения сохраняются)")
    parser.add_argument("--map", action="store_true",
                        help="записать data/processed/city_map.csv из решений decision=same")
    args = parser.parse_args()

    stats = load_city_stats()
    candidates = build_candidates(stats)

    if args.review:
        undecided = write_review_csv(candidates, stats, load_old_decisions())
        print(f"\nСохранено: {_REVIEW_CSV} (нерешённых пар: {undecided}) — "
              "заполните decision=same/different и повторите с --map")
    print_report(stats, candidates)
    if args.map:
        city_map = build_city_map(stats)
        write_map_csv(city_map, stats)
        print(f"Сохранено: {_MAP_CSV} ({len(city_map)} городов в same-группах)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
