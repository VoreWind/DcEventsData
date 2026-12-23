"""Персональный профиль участника по собранным данным.

Запуск самостоятельно:
    python -m src.profile --name "Светлана Зырянова"
    python -m src.profile --name "..." --out profiles/svetlana_zyryanova.md

Входы:
  - data/processed/participants_*.csv  (итерация 4)
  - data/processed/name_map.csv        (итерация 5)
  - data/needs_review.csv              (решения decision=same)
  - data/processed/events.csv          (итерация 2: event_id → год, название)

Личность = каноническое имя + слияния decision=same (как в report.py).
ВАЖНО: место в результате берётся из любой строки, где имя встречается в
competitor_name ИЛИ partner_name, — в паре место общее у обоих танцоров,
иначе теряются результаты «как у партнёра» (проверено на HONEY FEST 2026:
2 место в JnJ Intermediate за партнёрю Федора Майборода).

Выход: markdown в stdout (по умолчанию) или в файл --out.
"""
from __future__ import annotations

import argparse
import csv
import glob
import sys
from collections import Counter, defaultdict
from pathlib import Path

from src import constants
from src.dedupe import canonicalize
from src.report import build_person_resolver


def _is_person(name: str, root: str, canonical_of: dict, find) -> bool:
    """Принадлежит ли имя ищемой личности (маски «***» исключены)."""
    if not name or "*" in name:
        return False
    canonical = canonical_of.get(name)
    return canonical is not None and find(canonical) == root


def _level_of(contest_name: str) -> str:
    low = contest_name.lower()
    for level, keywords in constants.CONTEST_LEVELS:
        if any(k in low for k in keywords):
            return level
    return "Прочее"


def collect(root: str, canonical_of: dict, find,
            years_of: dict, event_names_of: dict) -> dict:
    """Собирает все упоминания личности по participants-CSV."""
    stats: dict = {
        "raw_names": Counter(),
        "events": set(),
        "comp_mentions": 0,
        "partner_mentions": 0,
        "roles": Counter(),
        "cities": Counter(),
        "countries": Counter(),
        "divisions": Counter(),
        "levels": Counter(),
        "results": [],
        "partners": Counter(),
    }
    paths = sorted(glob.glob(str(constants.PROCESSED_DIR / "participants_*.csv")))
    if not paths:
        print("ОШИБКА: нет participants_*.csv — сначала выполните python -m src.run_all",
              file=sys.stderr)
        sys.exit(1)
    for path in paths:
        event_id = path.rsplit("participants_", 1)[1].removesuffix(".csv")
        with open(path, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                cn = (row.get("competitor_name") or "").strip()
                pn = (row.get("partner_name") or "").strip()
                as_competitor = _is_person(cn, root, canonical_of, find)
                as_partner = _is_person(pn, root, canonical_of, find)
                if not (as_competitor or as_partner):
                    continue
                stats["events"].add(event_id)
                stats["divisions"][row["division_type"]] += 1
                # Каноническое название конкурса (итерация 9): JnJ-семейство
                # схлопнуто, уровень в имени сохраняется — _level_of работает.
                contest_name = row.get("contest_canonical") or row["contest_name"]
                stats["levels"][_level_of(contest_name)] += 1
                if as_competitor:
                    stats["comp_mentions"] += 1
                    stats["raw_names"][cn] += 1
                    stats["roles"][row["role"]] += 1
                    if row.get("competitor_city"):
                        stats["cities"][row["competitor_city"]] += 1
                    if row.get("competitor_country"):
                        stats["countries"][row["competitor_country"]] += 1
                if as_partner:
                    stats["partner_mentions"] += 1
                    stats["raw_names"][pn] += 1
                    if row.get("partner_city"):
                        stats["cities"][row["partner_city"]] += 1
                    if row.get("partner_country"):
                        stats["countries"][row["partner_country"]] += 1
                # Место в паре — общее; строка даёт результат обоим.
                rank_raw = (row.get("rank") or "").strip()
                if rank_raw.isdigit():
                    other = pn if as_competitor else cn
                    stats["results"].append({
                        "rank": int(rank_raw),
                        "year": years_of.get(event_id, "?"),
                        "event": event_names_of.get(event_id, event_id),
                        "contest": contest_name,
                        "round": row["round_name"],
                        "is_final": row["is_final"] == "True",
                        "partner": other if "*" not in other else "",
                    })
                    if other and "*" not in other:
                        stats["partners"][other] += 1
    return stats


def _variants_text(root: str, canonical_of: dict, find) -> str:
    """Текст про дубли: сырые написания и слияния decision=same."""
    raws = sorted({raw for raw, c in canonical_of.items() if find(c) == root})
    canonicals = sorted({c for c in set(canonical_of.values()) if find(c) == root})
    if len(canonicals) > 1:
        return "слиты в одну личность (decision=same): " + ", ".join(canonicals)
    if len(raws) > 1:
        return "варианты написания: " + ", ".join(raws)
    return f"нет — единственное написание «{raws[0]}»" if raws else "нет данных"


def _trajectory(stats: dict, per_year: dict) -> str:
    active = sorted(y for y, n in per_year.items() if n > 0)
    if not active:
        return "Нет данных о мероприятиях."
    y0, y1 = active[0], active[-1]
    gaps = [str(y) for y in range(int(y0), int(y1) + 1) if str(y) not in per_year]
    peak_n = max(per_year.values())
    peak_years = [y for y, n in sorted(per_year.items()) if n == peak_n]
    parts = [f"Активна {y0}–{y1}"]
    if gaps:
        parts.append(f"перерывы: {', '.join(gaps)}")
    parts.append(f"пик — {', '.join(peak_years)} (по {peak_n} мероприятий)")
    podium = Counter(r["rank"] for r in stats["results"] if r["rank"] <= 3)
    if podium:
        parts.append("призовые места: " + "; ".join(
            f"{n}×{r}-е" for r, n in sorted(podium.items())))
    else:
        parts.append("призов нет")
    return "; ".join(parts) + "."


def render(stats: dict, root: str, canonical_of: dict, find, per_year: dict) -> str:
    display = stats["raw_names"].most_common(1)[0][0] if stats["raw_names"] else "?"
    city = stats["cities"].most_common(1)[0][0] if stats["cities"] else "?"
    country = stats["countries"].most_common(1)[0][0] if stats["countries"] else "?"
    roles = ", ".join(f"{r} ({n})" for r, n in stats["roles"].most_common()) or "—"
    years = sorted(per_year)
    y0, y1 = (years[0], years[-1]) if years else ("?", "?")
    finals = sum(1 for r in stats["results"] if r["is_final"])
    mentions = stats["comp_mentions"] + stats["partner_mentions"]

    lines = [
        f"# {display}",
        "",
        f"**Город/страна:** {city}, {country}",
        f"**Роль:** {roles}",
        f"**Всего мероприятий:** {len(stats['events'])} ({y0}–{y1}), {mentions} упоминаний: "
        f"{stats['comp_mentions']} как конкурент, {stats['partner_mentions']} в поле партнёра; "
        f"{len(stats['results'])} результатов с местом, из них {finals} — финалы",
        f"**Дубли/варианты:** {_variants_text(root, canonical_of, find)}",
        "",
        "## По годам (мероприятий)",
        "",
        "| Год | Мероприятий |",
        "|-----|-------------|",
    ]
    for y in years:
        lines.append(f"| {y} | {per_year[y]} |")

    div_total = sum(stats["divisions"].values())
    div_text = ", ".join(f"{d} — {n}" for d, n in stats["divisions"].most_common())
    lvl_text = ", ".join(f"{l} — {n}" for l, n in stats["levels"].most_common())
    lines += [
        "",
        "## Профиль",
        "",
        f"Форматы: {div_text}.",
        f"Уровни конкурсов: {lvl_text}.",
    ]

    lines += [
        "",
        "## Лучшие результаты",
        "",
    ]
    podium = Counter(r["rank"] for r in stats["results"] if r["rank"] <= 3)
    if podium:
        lines.append("**Пьедестал:** " + "; ".join(
            f"{n}×{r}-е место" for r, n in sorted(podium.items())) + ".")
    else:
        lines.append("**Пьедестала нет.**")
    lines += [
        "",
        "| Место | Год | Мероприятие | Конкурс | Раунд | Партнёр |",
        "|-------|-----|-------------|---------|-------|---------|",
    ]
    top = sorted(stats["results"], key=lambda r: (r["rank"], r["year"]))[:constants.PROFILE_TOP_RESULTS]
    for r in top:
        lines.append(f"| {r['rank']} | {r['year']} | {r['event']} | {r['contest']} "
                     f"| {r['round']} | {r['partner'] or '—'} |")

    podium_partners = sorted({r["partner"] for r in stats["results"]
                              if r["rank"] <= 3 and r["partner"]})
    lines += [
        "",
        "## Партнёры",
        "",
        f"Уникальных партнёров: {len(stats['partners'])}"
        + (f"; призовые пары: {', '.join(podium_partners)}" if podium_partners else "") + ".",
        "",
        "| Партнёр | Раз |",
        "|---------|-----|",
    ]
    for p, n in stats["partners"].most_common(constants.PROFILE_TOP_PARTNERS):
        lines.append(f"| {p} | {n} |")
    rest = len(stats["partners"]) - min(len(stats["partners"]), constants.PROFILE_TOP_PARTNERS)
    if rest > 0:
        lines.append(f"| остальные ({rest}) | по 1 |" if
                     all(n == 1 for _, n in stats["partners"].most_common()[constants.PROFILE_TOP_PARTNERS:])
                     else f"| остальные ({rest}) | — |")

    lines += ["", "## Траектория", "", _trajectory(stats, per_year), ""]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Персональный профиль участника danceconvention.net по data/processed")
    parser.add_argument("--name", required=True,
                        help='Имя участника, напр. "Светлана Зырянова"')
    parser.add_argument("--out",
                        help="Путь для сохранения markdown (по умолчанию — stdout)")
    args = parser.parse_args()

    name_map_path = constants.PROCESSED_DIR / "name_map.csv"
    if not name_map_path.exists():
        print("ОШИБКА: нет data/processed/name_map.csv — сначала выполните python -m src.dedupe",
              file=sys.stderr)
        return 1
    with open(name_map_path, encoding="utf-8", newline="") as fh:
        canonical_of = {r["raw_name"]: r["canonical_name"] for r in csv.DictReader(fh)}

    events_path = constants.PROCESSED_DIR / "events.csv"
    if not events_path.exists():
        print("ОШИБКА: нет data/processed/events.csv — сначала выполните python -m src.fetch_events",
              file=sys.stderr)
        return 1
    events_rows = list(csv.DictReader(open(events_path, encoding="utf-8", newline="")))
    years_of = {r["event_id"]: r["year"] for r in events_rows}
    event_names_of = {r["event_id"]: r["name"] for r in events_rows}

    find, _ = build_person_resolver()
    target = canonicalize(args.name)
    if target not in set(canonical_of.values()):
        print(f"ОШИБКА: имя {args.name!r} (канон {target!r}) не найдено в name_map.csv",
              file=sys.stderr)
        return 1
    root = find(target)

    stats = collect(root, canonical_of, find, years_of, event_names_of)
    if not stats["events"]:
        print(f"ОШИБКА: у личности {args.name!r} нет ни одного упоминания в данных",
              file=sys.stderr)
        return 1

    per_year: dict = defaultdict(int)
    event_years: dict = {}
    for event_id in stats["events"]:
        y = years_of.get(event_id, "?")
        event_years.setdefault(y, set()).add(event_id)
    for y, evs in event_years.items():
        per_year[y] = len(evs)

    markdown = render(stats, root, canonical_of, find, per_year)
    if args.out:
        target_path = Path(args.out)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_text(markdown, encoding="utf-8")
        print(f"Сохранено: {target_path}")
    else:
        print(markdown)
    return 0


if __name__ == "__main__":
    sys.exit(main())