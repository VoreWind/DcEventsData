"""Применение решений ревью имён: алиасы raw→canonical (итерация 15d, шаг 1).

Запуск самостоятельно:
    python -m src.name_decisions            # отчёт (по умолчанию)
    python -m src.name_decisions --apply    # запись data/processed/name_aliases.csv

Зачем отдельный файл, а не допись в needs_review.csv: dedupe.py ПЕРЕГЕНЕРИРУЕТ
needs_review.csv из вычисленных пар, и дописанные строки при следующем прогоне
исчезнут (сохраняются только решения для повторно вычислимых пар).
name_aliases.csv — самостоятельный долговечный файл; report.py читает его
(union-find поверх needs_review.csv).

Источники алиасов:
  - decision=same из needs_review_surnames / needs_review_translit /
    needs_review_unmatched (PDF-имя → site-канон);
  - CONFIRMED_ALIASES — ручные слияния мимо ревью (решение пользователя
    2026-12-29: prelim-строки Мисченко/Бреднева/Макаревич, подсвеченные
    только багом ложной близости, исправленным в 15e);
  - расширение вариантами: сырые имена из needs_review_pdfs.csv, близкие к
    имени блока (_script_free или lev≤1), — покрытие латинских сирот
    («Evgeniya Romanenkova» ↔ «Евгения Романенкова»).

Словарь решений needs_review_unmatched.csv (решения пользователя 2026-12-29):
  same      — один человек (в т.ч. «пропуск»: размечен явно, чтобы пустые
              нерассмотренные блоки при регенерации не слились молча);
  different — разные люди;
  couple    — имена корректны, но в блоке ДВА разных человека: вместе не
              учитываются, каждый — отдельная личность (алиасов нет).

Цель слияния: canonicalize(csv_name), если она есть в name_map, иначе
canonicalize(pdf_name), иначе блок пропускается с предупреждением.
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from collections import Counter
from pathlib import Path

from src import constants
from src.dedupe import canonicalize, levenshtein
from src.pdf_review import (_split_persons, _script_free)

ALIASES_CSV = constants.PROCESSED_DIR / "name_aliases.csv"
REVIEW_ROWS_CSV = constants.DATA_DIR / "needs_review_pdfs.csv"
DECISION_FILES = (
    ("surnames", constants.DATA_DIR / "needs_review_surnames.csv", "surname_change"),
    ("translit", constants.DATA_DIR / "needs_review_translit.csv", "translit"),
    ("unmatched", constants.DATA_DIR / "needs_review_unmatched.csv", "unmatched"),
)
ALIAS_COLUMNS = ["raw_name", "canonical_name", "reason", "source"]

# Ручные слияния, подтверждённые пользователем 2026-12-29 (B): prelim-строки,
# которые ревью больше не видит (unmatched-prelim не ревьюится по дизайну
# итерации 15; подсвечены они были только багом, исправленным в 15e).
CONFIRMED_ALIASES = [
    ("Anna Mishchenko", "Анна Коткина"),
    ("Yekaterina Bredneva", "Екатерина Чёрная"),
    ("Вероника Макаревич", "Veronika Michel"),
]


def _strip_decorations(name: str) -> str:
    """Снять скобки/кавычки («(Мария Архандопуло)» — альт-партнёр в PDF)."""
    return re.sub(r"[()«»\[\]\"'’`]", " ", name or "").strip()


def _is_spelling_variant(a: str, b: str) -> bool:
    """Вариант НАПИСАНИЯ того же имени: совпадение script-free форм или lev≤1.

    Строже _name_close (lev≤2): тот ловил разных людей с lev-2 фамилиями
    («Александр Тарасов» → «alexander karasev» — ложный алиас, фикс
    2026-12-29). lev считается по формам без зависимости от письма."""
    fa, fb = _script_free(a), _script_free(b)
    if not fa or not fb:
        return False
    if fa == fb:
        return True
    return levenshtein(fa, fb, limit=1) <= 1


def _load_name_map() -> set[str]:
    path = constants.PROCESSED_DIR / "name_map.csv"
    canon: set[str] = set()
    if path.exists():
        with open(path, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                canon.add(row["canonical_name"])
    return canon


def _load_same_blocks() -> list[dict]:
    blocks = []
    for kind, path, reason in DECISION_FILES:
        if not path.exists():
            continue
        with open(path, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                if (row.get("decision") or "").strip().lower() != "same":
                    continue
                blocks.append({"kind": kind, "reason": reason,
                               "group_id": row.get("group_id", ""),
                               "group_key": row.get("group_key", ""),
                               "pdf_name": row.get("pdf_name", ""),
                               "csv_name": row.get("csv_name", "")})
    return blocks


def _person_names_from_review() -> Counter:
    """Сырые имена личностей из строк ревью (пары «A / B» расщеплены)."""
    counter: Counter = Counter()
    if not REVIEW_ROWS_CSV.exists():
        return counter
    with open(REVIEW_ROWS_CSV, encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            for person in _split_persons(row.get("pdf_name", "")):
                counter[person] += 1
    return counter


def _target_canonical(pdf_name: str, csv_name: str, name_map: set[str],
                     block: dict) -> str | None:
    for cand in (csv_name, pdf_name):
        canon = canonicalize(cand or "")
        if canon and canon in name_map:
            return canon
    print(f"ПРЕДУПРЕЖДЕНИЕ: блок {block['group_id']} ({block['kind']}): "
          f"ни одна сторона не в name_map — пропуск ({pdf_name!r} / {csv_name!r})",
          file=sys.stderr)
    return None


def build() -> tuple[list[dict], dict]:
    """(алиасы, статистика). Алиасы: raw_name, canonical_name, reason, source."""
    name_map = _load_name_map()
    blocks = _load_same_blocks()
    persons = _person_names_from_review()

    aliases: dict[tuple[str, str], dict] = {}
    stats = {"blocks": len(blocks), "skipped": 0, "confirmed": 0,
             "expanded": 0, "both_in_data": 0}

    def add(raw: str, target: str, reason: str, source: str) -> bool:
        raw = _strip_decorations(raw)
        raw_canon = canonicalize(raw)
        if not raw_canon or raw_canon == target:
            return False
        key = (raw_canon, target)
        if key in aliases:
            return False
        aliases[key] = {"raw_name": raw or raw_canon,
                        "canonical_name": target, "reason": reason,
                        "source": source}
        # target гарантированно в name_map; raw_canon — если имя есть и на сайте
        if raw_canon in name_map:
            stats["both_in_data"] += 1
        return True

    for block in blocks:
        target = _target_canonical(block["pdf_name"], block["csv_name"],
                                   name_map, block)
        if target is None:
            stats["skipped"] += 1
            continue
        source = f"{block['kind']}#{block['group_id']}"
        add(block["pdf_name"], target, block["reason"], source)
        # расширение вариантами: сырые имена ревью, близкие к pdf_name блока
        pdf_canon = canonicalize(block["pdf_name"] or "")
        for person in persons:
            p_canon = canonicalize(person)
            if p_canon == pdf_canon or p_canon == target:
                continue
            if _is_spelling_variant(person, block["pdf_name"]):
                if add(person, target, block["reason"], f"{source}+вариант"):
                    stats["expanded"] += 1

    for pdf_raw, site_raw in CONFIRMED_ALIASES:
        target = canonicalize(site_raw)
        if target not in name_map:
            print(f"ПРЕДУПРЕЖДЕНИЕ: confirmed-цель {site_raw!r} не в name_map — "
                  f"алиас всё равно записан", file=sys.stderr)
        if add(pdf_raw, target, "confirmed", "confirmed 2026-12-29"):
            stats["confirmed"] += 1

    return sorted(aliases.values(),
                  key=lambda a: (a["reason"], a["canonical_name"], a["raw_name"])), stats


def _apply(aliases: list[dict]) -> None:
    tmp = ALIASES_CSV.with_suffix(".csv.tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=ALIAS_COLUMNS)
        writer.writeheader()
        writer.writerows(aliases)
    tmp.replace(ALIASES_CSV)


def _report(aliases: list[dict], stats: dict) -> None:
    by_reason = Counter(a["reason"] for a in aliases)
    print(f"Блоков same: {stats['blocks']} (пропущено: {stats['skipped']})")
    print(f"Confirmed-алиасов (ручные): {stats['confirmed']}")
    print(f"Вариантов добавлено расширением: {stats['expanded']}")
    print(f"Алиасов итого: {len(aliases)} ({dict(by_reason)})")
    print(f"Моментальных слияний в report (обе стороны в name_map): "
          f"{stats['both_in_data']}")
    kilkis = [a for a in aliases if a["canonical_name"] == "evgeniya kilkis"]
    if kilkis:
        print("\nКилькис (проверка решения пользователя):")
        for a in kilkis:
            print(f"  {a['raw_name']!r} -> {a['canonical_name']} [{a['reason']}]")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Применение решений ревью имён: data/processed/name_aliases.csv")
    parser.add_argument("--apply", action="store_true",
                        help="записать name_aliases.csv (иначе только отчёт)")
    args = parser.parse_args()
    aliases, stats = build()
    _report(aliases, stats)
    if args.apply:
        _apply(aliases)
        print(f"\nСохранено: {ALIASES_CSV} ({len(aliases)} алиасов)")
    else:
        print("\n(отчёт; для записи: --apply)")
    return 0


if __name__ == "__main__":
    sys.exit(main())