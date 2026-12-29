"""Связка строк PDF раундов со строками participants-CSV (итерация 15 PLAN.md).

Запуск самостоятельно:
    python -m src.pdf_match [--limit N] [--seed S]        # отчёт покрытия матчинга
    python -m src.pdf_match --review [--limit N]          # ... + needs_review_pdfs.csv

Правило связи: (round_id, роль из заголовка PDF) + имя через канонизацию
(src.dedupe.canonicalize), транслит (constants.TRANSLIT_RU) и нечёткое сравнение
(levenshtein ≤ MAX_NAME_DISTANCE при длине ≥ MIN_FUZZY_LEN). Подозрительные
случаи (ambiguous/fuzzy) — в data/needs_review_pdfs.csv с рекомендацией,
АВТОСклейки нет (правило 5 AGENTS.md).

Ожидаемая асимметрия: в CSV отборов только зафиксированные ранги (подмножество),
в PDF — все участники отбора, поэтому unmatched у отборов — норма (покрытие
считается отдельно для finals и отборов).
"""
from __future__ import annotations

import argparse
import csv
import random
import re
import sys
from collections import Counter, defaultdict

from src import constants
from src.dedupe import MASK_MARKER, canonicalize, levenshtein, transliterate
from src.fetch_pdfs import collect_rounds
from src.pdf_parse import iter_round_ids, parse_round

REVIEW_CSV = constants.DATA_DIR / "needs_review_pdfs.csv"
REVIEW_COLUMNS = ["round_id", "event_id", "year", "pdf_name", "side",
                  "csv_candidates", "reason", "recommendation", "decision"]
MIN_FUZZY_LEN = 6
SIDE_PATTERNS = (
    ("leader", re.compile(r"leader|лидер", re.IGNORECASE)),
    ("follower", re.compile(r"follower|партнер|partner|фолловер", re.IGNORECASE)),
)


_round_events_cache: dict[str, tuple[str, str]] | None = None


def load_round_events() -> dict[str, tuple[str, str]]:
    """roundId → (event_id, year) по RU-выборке (кэш на процесс)."""
    global _round_events_cache
    if _round_events_cache is not None:
        return _round_events_cache
    events_path = constants.PROCESSED_DIR / "events.csv"
    with open(events_path, encoding="utf-8", newline="") as fh:
        selection = {r["event_id"]: r for r in csv.DictReader(fh)
                     if r.get("country") == constants.EVENT_COUNTRY}
    mapping: dict[str, tuple[str, str]] = {}
    for event_id, event in selection.items():
        for round_info in collect_rounds(event_id):
            mapping[str(round_info["roundId"])] = (event_id, event["year"])
    _round_events_cache = mapping
    return mapping


def load_round_rows(event_id: str, round_id: str) -> list[dict]:
    """Строки participants-CSV одного раунда."""
    path = constants.PROCESSED_DIR / f"participants_{event_id}.csv"
    with open(path, encoding="utf-8", newline="") as fh:
        return [r for r in csv.DictReader(fh) if r["round_id"] == round_id]


def name_keys(csv_name: str) -> set[str]:
    """Ключи сопоставления имени из CSV: канон + канон транслита."""
    canon = canonicalize(csv_name)
    keys = {canon}
    translit = canonicalize(transliterate(canon))
    if translit != canon:
        keys.add(translit)
    return keys


def _canon_for_match(name: str) -> str:
    """Канон для сопоставления: + снятие скобок/кавычек («(Анна Кондакова)»
    в PDF — альтернативный партнёр; скобки мешали exact-совпадению)."""
    cleaned = re.sub(r"[()«»\[\]\"'’`]", " ", name)
    return canonicalize(cleaned)


def _variants(name_canon: str) -> set[str]:
    """Канон имени + канон его транслита (TRANSLIT_RU только кириллица→латиница,
    латиница проходит как есть — поэтому вариант нужен обеим сторонам)."""
    variants = {name_canon}
    translit = canonicalize(transliterate(name_canon))
    if translit != name_canon:
        variants.add(translit)
    return variants


def compare_names(pdf_name: str, csv_name: str) -> str | None:
    """Степень совпадения имён PDF и CSV: exact/translit/fuzzy или None.

    Порог нечёткого сравнения единый — MAX_NAME_DISTANCE (как в dedupe).
    Осознанно БЕЗ ослабления для кросс-скриптовых пар: опыт 2026-12-28 —
    «+1 между кириллицей и латиницей» поднимал ambiguous с 18% до 79%
    (слишком мягкий порог матчил разных людей); оставшиеся кросс-скриптовые
    расхождения («mariya arxandopulo» vs «maria arkhandopulo», lev=3) —
    в needs_review_pdfs.csv на решение человека, а не в автомат.
    """
    kp = _canon_for_match(pdf_name)
    if not kp or MASK_MARKER in kp:
        return None
    kc = _canon_for_match(csv_name)
    if not kc or MASK_MARKER in kc:
        return None
    if kp == kc:
        return "exact"
    pdf_variants = _variants(kp)
    csv_variants = _variants(kc)
    if pdf_variants & csv_variants:
        return "translit"
    if min(map(len, pdf_variants | csv_variants)) < MIN_FUZZY_LEN:
        return None
    for a in pdf_variants:
        for b in csv_variants:
            if levenshtein(a, b) <= constants.MAX_NAME_DISTANCE:
                return "fuzzy"
    return None


def _title_side(title: str) -> str | None:
    for side, pattern in SIDE_PATTERNS:
        if pattern.search(title or ""):
            return side
    return None


def _match_person(pdf_name: str, rows: list[dict], side: str | None) -> dict:
    """Одно имя PDF → лучшие кандидаты среди строк раунда.

    Возвращает {"kind": exact|translit|fuzzy|ambiguous|unmatched|masked,
                "rows": [(row, side_field, degree)], "degree": ...}.
    """
    if MASK_MARKER in (pdf_name or ""):
        return {"kind": "masked", "rows": [], "degree": None}
    candidates: list[tuple[dict, str, str]] = []
    for row in rows:
        if side == "leader" and row.get("role") == "FOLLOWER":
            continue
        if side == "follower" and row.get("role") == "LEADER":
            continue
        for field in ("competitor_name", "partner_name"):
            csv_name = (row.get(field) or "").strip()
            if not csv_name:
                continue
            degree = compare_names(pdf_name, csv_name)
            if degree:
                candidates.append((row, field, degree))
    if not candidates:
        return {"kind": "unmatched", "rows": [], "degree": None}
    best = min(candidates, key=lambda c: RANK_ORDER[c[2]])
    # Спорно только если кандидаты — РАЗНЫЕ люди (разные канон-имена);
    # несколько строк с одинаковым именем (один человек в двух парах JnJ)
    # — не спор, берём лучшего.
    distinct_people = {canonicalize(c[0].get(c[1]) or "") for c in candidates}
    if len(distinct_people) > 1:
        return {"kind": "ambiguous", "rows": candidates, "degree": best[2]}
    return {"kind": best[2], "rows": [best], "degree": best[2]}


RANK_ORDER = {"exact": 0, "translit": 1, "fuzzy": 2}


def _best_degree(deg_a: str | None, deg_b: str | None) -> str | None:
    found = [d for d in (deg_a, deg_b) if d]
    return min(found, key=lambda d: RANK_ORDER[d]) if found else None


def _row_pair_degree(row: dict, pdf_leader: str, pdf_follower: str) -> str | None:
    """Степень совпадения пары с одной строкой CSV (оба имени, любой порядок полей)."""
    degrees = []
    for pdf_name in (pdf_leader, pdf_follower):
        best = None
        for field in ("competitor_name", "partner_name"):
            d = compare_names(pdf_name, (row.get(field) or "").strip())
            if d and (best is None or RANK_ORDER[d] < RANK_ORDER[best]):
                best = d
        if best is None:
            return None
        degrees.append(best)
    return _best_degree(*degrees)


def _cross_script_degree(pdf_name: str, csv_name: str) -> bool:
    """Кросс-скриптовая близость имён до CROSS_SCRIPT_FUZZY_MAX (для контекста пары)."""
    kp = _canon_for_match(pdf_name)
    kc = _canon_for_match(csv_name)
    if not kp or not kc or MASK_MARKER in kp or MASK_MARKER in kc:
        return False
    if _has_cyrillic(kp) == _has_cyrillic(kc):
        return False
    for a in _variants(kp):
        for b in _variants(kc):
            if levenshtein(a, b, limit=constants.CROSS_SCRIPT_FUZZY_MAX) <= constants.CROSS_SCRIPT_FUZZY_MAX:
                return True
    return False


def _has_cyrillic(text: str) -> bool:
    return any("\u0400" <= ch <= "\u04ff" for ch in text)


def match_pair(pdf_leader: str, pdf_follower: str,
               rows: list[dict]) -> dict:
    """Пара финала → строка раунда, где совпали ОБА имени (или спор/промах).

    Три ступени строги: (1) оба имени совпали в одной строке (exact/translit/
    fuzzy); (2) кросс-скриптовый контекст — одно имя совпало точно/транслитом,
    второе близко до CROSS_SCRIPT_FUZZY_MAX (degree=fuzzy → needs_review);
    (3) замаскированное имя в PDF («*******» — irreducible, бывает и в PDF):
    пара матчится по второй стороне, kind=masked.
    """
    leader_masked = MASK_MARKER in (pdf_leader or "")
    follower_masked = MASK_MARKER in (pdf_follower or "")
    if leader_masked and follower_masked:
        return {"kind": "masked", "rows": [], "degree": None}
    if leader_masked or follower_masked:
        known = pdf_follower if leader_masked else pdf_leader
        outcome = _match_person(known, rows, None)
        if outcome["kind"] in ("exact", "translit", "fuzzy"):
            return {"kind": "masked", "rows": outcome["rows"],
                    "degree": outcome["degree"]}
        return outcome
    if not pdf_leader or not pdf_follower:
        return _match_person(pdf_leader or pdf_follower, rows, None)
    pair_candidates = []
    context_candidates = []
    for row in rows:
        degree = _row_pair_degree(row, pdf_leader, pdf_follower)
        if degree:
            pair_candidates.append((row, degree))
            continue
        # контекстная ступень: одна сторона пары совпала (любая степень),
        # вторая кросс-скриптово близка до CROSS_SCRIPT_FUZZY_MAX
        names_fields = ((pdf_leader, pdf_follower), (pdf_follower, pdf_leader))
        for name, other in names_fields:
            matched = any(compare_names(name, (row.get(f) or "").strip())
                          for f in ("competitor_name", "partner_name"))
            if not matched:
                continue
            near = any(_cross_script_degree(other, (row.get(f) or "").strip())
                       for f in ("competitor_name", "partner_name"))
            if near:
                context_candidates.append((row, "fuzzy"))
                break
    if len(pair_candidates) == 1:
        row, degree = pair_candidates[0]
        return {"kind": degree, "rows": [(row, "", degree)], "degree": degree}
    if len(pair_candidates) > 1:
        return {"kind": "ambiguous",
                "rows": [(row, "", degree) for row, degree in pair_candidates],
                "degree": pair_candidates[0][1]}
    if len(context_candidates) == 1:
        row, degree = context_candidates[0]
        return {"kind": degree, "rows": [(row, "", degree)], "degree": degree}
    if context_candidates:
        return {"kind": "ambiguous",
                "rows": [(row, "", degree) for row, degree in context_candidates],
                "degree": "fuzzy"}
    return {"kind": "unmatched", "rows": [], "degree": None}


def _csv_names_of(outcome: dict) -> list[str]:
    """Сырые имена CSV-кандидатов результата матчинга (без масок, отсортированные)."""
    names: set[str] = set()
    for row, field, _ in outcome["rows"]:
        fields = (field,) if field else ("competitor_name", "partner_name")
        for f in fields:
            value = (row.get(f) or "").strip()
            if value and MASK_MARKER not in value:
                names.add(value)
    return sorted(names)


def match_round(round_id: str, parsed: dict | None = None) -> dict:
    """Матчинг одного раунда: строки PDF × строки CSV.

    Возвращает {"round_id", "event_id", "year", "kind", "side",
                "results": [{"name", "side", "kind", "csv_names", "rank"}]}.
    """
    mapping = load_round_events()
    event_id, year = mapping.get(str(round_id), ("", ""))
    if not event_id:
        raise ValueError(f"раунд {round_id} не найден в RU-выборке events")
    parsed = parsed or parse_round(str(round_id))
    rows = load_round_rows(event_id, str(round_id))
    side = _title_side(parsed.get("title", ""))
    results = []
    for table in parsed.get("tables", []):
        if table["kind"] != "main":
            continue
        for record in table["rows"]:
            names = [record.get("leader") or "", record.get("follower") or ""]
            names = [n for n in names if n]
            if len(names) >= 2:
                outcome = match_pair(names[0], names[1], rows)
            else:
                outcome = _match_person(names[0], rows, side)
            results.append({
                "name": " / ".join(names),
                "side": side or "",
                "kind": outcome["kind"],
                "degree": outcome["degree"],
                "csv_names": _csv_names_of(outcome),
                "rank": (outcome["rows"][0][0].get("rank", "")
                         if outcome["rows"] else ""),
            })
    return {"round_id": str(round_id), "event_id": event_id, "year": year,
            "kind": parsed["kind"], "side": side or "", "results": results}


def audit(limit: int | None = None, seed: int = 20261228) -> dict:
    """Покрытие матчинга по выборке (или всем) раундам кэша PDF."""
    round_ids = iter_round_ids()
    if limit is not None and limit < len(round_ids):
        round_ids = random.Random(seed).sample(round_ids, limit)
    stats: dict[str, Counter] = defaultdict(Counter)
    review_rows: list[dict] = []
    for rid in round_ids:
        try:
            report = match_round(rid)
        except (ValueError, FileNotFoundError, OSError) as exc:
            stats["_errors"][str(exc)[:60]] += 1
            continue
        for item in report["results"]:
            stats[report["kind"]][item["kind"]] += 1
            # в review: спорные совпадения везде; unmatched — только финалы
            # (у отборов/полуфиналов в CSV лишь зафиксированные ранги, и
            # отсутствие пары в CSV — норма, а не проблема)
            disputed = (item["kind"] in ("ambiguous", "fuzzy")
                        or (report["kind"] == "final"
                            and item["kind"] == "unmatched"))
            if disputed:
                review_rows.append({
                    "round_id": report["round_id"], "event_id": report["event_id"],
                    "year": report["year"], "pdf_name": item["name"],
                    "side": item["side"],
                    "csv_candidates": "; ".join(item["csv_names"]),
                    "reason": item["kind"],
                    "recommendation": "different" if item["kind"] == "ambiguous"
                    else "?",
                    "decision": "",
                })
    return {"rounds": len(round_ids), "stats": {k: dict(v) for k, v in stats.items()},
            "review": review_rows}


def write_review_csv(review_rows: list[dict]) -> int:
    """Пишет needs_review_pdfs.csv, сохраняя решения прошлых запусков."""
    old: dict[tuple, str] = {}
    if REVIEW_CSV.exists():
        with open(REVIEW_CSV, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                key = (row.get("round_id", ""), row.get("pdf_name", ""))
                decision = (row.get("decision") or "").strip()
                if decision:
                    old[key] = decision
    for row in review_rows:
        decision = old.get((row["round_id"], row["pdf_name"]))
        if decision:
            row["decision"] = decision
    with open(REVIEW_CSV, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=REVIEW_COLUMNS)
        writer.writeheader()
        writer.writerows(sorted(review_rows, key=lambda r: (r["year"], r["round_id"])))
    return len(review_rows)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Связка PDF раундов с participants-CSV (итерация 15)")
    parser.add_argument("--audit", action="store_true", default=True,
                        help="отчёт покрытия матчинга по раундам (режим по умолчанию)")
    parser.add_argument("--review", action="store_true",
                       help="дополнительно записать data/needs_review_pdfs.csv "
                            "(решения прошлых запусков сохраняются)")
    parser.add_argument("--limit", type=int, default=None,
                        help="число случайных раундов (default — все)")
    parser.add_argument("--seed", type=int, default=20261228)
    args = parser.parse_args()

    report = audit(limit=args.limit, seed=args.seed)
    print(f"Раундов просмотрено: {report['rounds']}")
    for kind in ("final", "prelim", "semi"):
        counts = report["stats"].get(kind, {})
        total = sum(counts.values())
        if not total:
            continue
        matched = total - counts.get("unmatched", 0)
        print(f"\n{kind}: строк {total}, смаплено {matched} ({matched / total:.1%})")
        for name, count in sorted(counts.items()):
            print(f"  {name}: {count}")
    if report["stats"].get("_errors"):
        print("\nОшибки:", report["stats"]["_errors"])
    if args.review:
        count = write_review_csv(report["review"])
        print(f"\nСохранено: {REVIEW_CSV} ({count} спорных строк)")
    else:
        print(f"\nСпорных строк: {len(report['review'])} "
              f"(запись: --review; решения в файле сохраняются)")
    return 0


if __name__ == "__main__":
    sys.exit(main())