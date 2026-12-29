"""Нормализация имён и поиск дублей (итерация 5 PLAN.md).

Запуск самостоятельно:
    python -m src.dedupe

Пул имён — competitor_name + partner_name из всех data/processed/participants_*.csv.
Выход:
  - data/processed/name_map.csv — raw_name → canonical_name (+ счётчики);
    исходные participants-CSV не меняются, словарь пригодится итерации 6;
  - data/needs_review.csv — подозрительные пары (транслит-совпадения и похожие
    имена). Автоматически ничего НЕ объединяется (AGENTS.md, правило 5).

Правила канонизации — в constants (APOSTROPHE_CHARS, TRANSLIT_RU, пороги).
"""
from __future__ import annotations

import csv
import glob
import re
import sys
from collections import defaultdict

from src import constants

MASK_MARKER = "*"


def canonicalize(name: str) -> str:
    """Детерминированная канонизация: регистр, пробелы, ё/е, апострофы."""
    name = name.strip()
    name = re.sub(r"\s+", " ", name)
    name = name.lower()
    name = name.replace("ё", "е").replace("Ё", "е")
    for ch in constants.APOSTROPHE_CHARS:
        name = name.replace(ch, "")
    return name.strip()


def transliterate(canonical: str) -> str:
    return "".join(constants.TRANSLIT_RU.get(ch, ch) for ch in canonical)


def levenshtein(a: str, b: str, limit: int | None = None) -> int:
    """Расстояние Левенштейна; ранний выход по разнице длин.

    limit — порог для раннего выхода (по умолчанию MAX_NAME_DISTANCE).
    ВАЖНО: сентинел «слишком далеко» = limit+1; вызывающий код обязан
    передавать свой порог, если он отличается (иначе чужой порог даёт
    ложную близость — баг 2026-12-29: _cross_script_degree с порогом 4
    получал сентинел 3 от порога 2 и считал любые кросс-скриптовые пары
    с разницей длин 3–4 «близкими»)."""
    if limit is None:
        limit = constants.MAX_NAME_DISTANCE
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def has_cyrillic(text: str) -> bool:
    return any("\u0400" <= ch <= "\u04ff" for ch in text)


def collect_names() -> tuple[dict, set]:
    """Собирает по всем participants-CSV: имя → (события, упоминания) и маски."""
    stats: dict[str, dict] = defaultdict(lambda: {"events": set(), "mentions": 0})
    masked: set[str] = set()
    for path in sorted(glob.glob(str(constants.PROCESSED_DIR / "participants_*.csv"))):
        event_id = path.rsplit("participants_", 1)[1].removesuffix(".csv")
        with open(path, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                for field in ("competitor_name", "partner_name"):
                    name = (row.get(field) or "").strip()
                    if not name:
                        continue
                    if MASK_MARKER in name:
                        masked.add(name)
                        continue
                    stats[name]["events"].add(event_id)
                    stats[name]["mentions"] += 1
    return stats, masked


def find_translit_pairs(canonicals: set) -> list[tuple[str, str]]:
    """Пары канонических имён, равные после транслита, но в разных алфавитах."""
    by_key: dict[str, set] = defaultdict(set)
    for c in canonicals:
        by_key[c].add(c)
        if has_cyrillic(c):
            by_key[transliterate(c)].add(c)
    pairs = []
    for group in by_key.values():
        if len(group) < 2:
            continue
        cyr = {c for c in group if has_cyrillic(c)}
        lat = group - cyr
        if cyr and lat:
            for a in sorted(cyr):
                for b in sorted(lat):
                    pairs.append((a, b))
    return pairs


def find_similar_pairs(canonicals: set) -> list[tuple[str, str]]:
    """Похожие пары: равная фамилия, разница в именах ≤ порога, части ≥ мин. длины."""
    by_surname: dict[str, list] = defaultdict(list)
    for c in canonicals:
        parts = c.split(" ")
        if len(parts) >= 2 and all(len(p) >= constants.MIN_NAME_PART_LEN for p in parts):
            by_surname[parts[-1]].append(parts)
    pairs = []
    for groups in by_surname.values():
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                a, b = groups[i], groups[j]
                if levenshtein(" ".join(a[:-1]), " ".join(b[:-1])) <= constants.MAX_NAME_DISTANCE:
                    pairs.append((" ".join(a), " ".join(b)))
    return sorted(pairs)


def main() -> int:
    stats, masked = collect_names()
    if not stats:
        print("ОШИБКА: нет data/processed/participants_*.csv — "
              "сначала выполните python -m src.run_all", file=sys.stderr)
        return 1

    canon_of = {name: canonicalize(name) for name in stats}
    canonicals = set(canon_of.values())

    name_map_path = constants.PROCESSED_DIR / "name_map.csv"
    with open(name_map_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["raw_name", "canonical_name", "events_count", "placements_count"])
        for name in sorted(stats):
            writer.writerow([name, canon_of[name],
                             len(stats[name]["events"]), stats[name]["mentions"]])

    stats_by_canon: dict[str, dict] = defaultdict(lambda: {"events": set(), "mentions": 0})
    for name, c in canon_of.items():
        stats_by_canon[c]["events"] |= stats[name]["events"]
        stats_by_canon[c]["mentions"] += stats[name]["mentions"]

    review_rows = []
    for reason, pairs in (("translit", find_translit_pairs(canonicals)),
                          ("similar", find_similar_pairs(canonicals))):
        for a, b in pairs:
            review_rows.append({
                "name_a": a, "name_b": b, "reason": reason,
                "a_events": len(stats_by_canon[a]["events"]),
                "b_events": len(stats_by_canon[b]["events"]),
                "a_canonical": a, "b_canonical": b,
            })

    review_path = constants.DATA_DIR / "needs_review.csv"
    # Сохраняем ручные решения (колонка decision) при перегенерации.
    # Ключ — отсортированная пара имён: порядок name_a/name_b в файле не важен.
    old_decisions: dict[tuple, str] = {}
    if review_path.exists():
        with open(review_path, encoding="utf-8", newline="") as fh:
            for lineno, row in enumerate(csv.DictReader(fh), start=2):
                key = tuple(sorted((row.get("name_a", ""), row.get("name_b", ""))))
                raw = (row.get("decision") or "").strip().lower()
                if not raw:
                    continue
                if raw in ("same", "samesame", "y", "yes", "да", "one", "один"):
                    old_decisions[key] = "same"
                elif raw in ("different", "diff", "n", "no", "нет", "н", "two", "два"):
                    old_decisions[key] = "different"
                else:
                    print(f"ПРЕДУПРЕЖДЕНИЕ: строка {lineno}: нераспознанный decision "
                          f"{raw!r} — решение пропущено (ожидается same/different)",
                          file=sys.stderr)
    for row in review_rows:
        key = tuple(sorted((row["name_a"], row["name_b"])))
        row["decision"] = old_decisions.get(key, "")

    review_path.parent.mkdir(parents=True, exist_ok=True)
    with open(review_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=[
            "name_a", "name_b", "reason", "a_events", "b_events",
            "a_canonical", "b_canonical", "decision"])
        writer.writeheader()
        writer.writerows(review_rows)

    translit_n = sum(1 for r in review_rows if r["reason"] == "translit")
    similar_n = len(review_rows) - translit_n
    print(f"Уникальных сырых имён: {len(stats)} (масок «***» исключено: {len(masked)})")
    print(f"Уникальных канонических имён: {len(canonicals)} "
          f"(схлопнуто канонизацией: {len(stats) - len(canonicals)})")
    print(f"Сохранено: {name_map_path}")
    print(f"Сохранено: {review_path} — пар translit: {translit_n}, similar: {similar_n}")
    print("Ничего автоматически не объединено; разберите needs_review.csv вручную.")
    return 0


if __name__ == "__main__":
    sys.exit(main())