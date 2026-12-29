"""Группировка спорных строк ревью PDF↔CSV в блоки (итерация 15c PLAN.md).

Запуск самостоятельно:
    python -m src.pdf_review

Зачем: data/needs_review_pdfs.csv — по строке на каждый спорный матч; одно и
то же расхождение повторяется по выпускам серий и раундам. Парные блоки
(«A / B» ↔ кандидаты) размывают решения: одно и то же имя фигурирует в
десятках combinaций с разными партнёрами. Здесь ревью переводится на
УРОВЕНЬ ЛИЧНОСТЕЙ и раскладывается по трём отдельным файлам:

  needs_review_translit.csv  — транслит/написание одного и того же имени
      (кириллица↔латиница, «Мария Архандопуло» ↔ «Maria Arkhandopulo»):
      блок = (имя из PDF, имя-кандидат из CSV), схлопнутый по всем раундам.
  needs_review_surnames.csv  — возможно, СМЕНА ФАМИЛИИ: одна сторона пары не
      сматчилась, но якорь по ВТОРОЙ стороне (тот же партнёр в PDF и CSV,
      позиционное правило competitor↔строка1/partner↔строка2, итерация 15b)
      даёт единственного кандидата нового имени. Блок = (старое, новое).
  needs_review_unmatched.csv — neither: пара из PDF вообще не нашлась в CSV.

Автоодобрение (решение пользователя 2026-12-28): имена, отличающиеся ТОЛЬКО
регистром («максим феоктистов» → «Максим Феоктистов»), считаются тем же
самым (decision=same) и В РЕВЬЮ НЕ ПОПАДАЮТ. Точные совпадения (после
канонизации) тоже не ревьюятся — в файл попадает только реальное расхождение.

Подтверждённые пользователем смены фамилии (CONFIRMED_CHANGE_NAMES) получают
decision=same автоматически. Решения сохраняются между запусками (ключ блока).
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
import unicodedata
from collections import Counter, defaultdict

from src import constants
from src.dedupe import canonicalize, levenshtein, transliterate
from src.pdf_match import (_canon_for_match, _cross_script_degree,
                           _variants, compare_names, load_round_events,
                           load_round_rows)
from src.pdf_parse import parse_round

REVIEW_CSV = constants.DATA_DIR / "needs_review_pdfs.csv"
TRANSLIT_CSV = constants.DATA_DIR / "needs_review_translit.csv"
SURNAMES_CSV = constants.DATA_DIR / "needs_review_surnames.csv"
UNMATCHED_CSV = constants.DATA_DIR / "needs_review_unmatched.csv"

BLOCK_COLUMNS = ["group_id", "group_key", "pdf_name", "csv_name", "hint",
                 "n_rows", "n_rounds", "years", "events",
                 "recommendation", "decision", "note"]

DEGREE_RANK = {"exact": 0, "translit": 1, "fuzzy": 2}


def _script_free(name: str) -> str:
    """Имя без зависимости от письма и диакритики: канон + транслит + NFKD.

    Диакритика (Š/ë/é/ç) снимается NFKD-разложением: иначе «Aleh Šachraj»
    не матчится с «Aleh Sachraj» при поиске в name_map (графля датасета
    судей, 2026-12-29: 100+ ложных synthetic из-за диакритики)."""
    base = canonicalize(transliterate(canonicalize(name)))
    decomposed = unicodedata.normalize("NFKD", base)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _name_forms(name: str) -> set[str]:
    """Формы имени: канон-без-письма + вариант x→kh (TRANSLIT_RU «х»→«x»,
    а латинские написания часто «kh»: «Архипова»→«arxipova» vs «Arkhipova»)."""
    base = _script_free(name)
    return {base, base.replace("x", "kh")}


# Смены фамилии, подтверждённые пользователем 2026-12-28 (пары сырых имён).
CONFIRMED_CHANGE_NAMES = [
    ("юлия лемаева", "юлия шаповалова"),
    ("гульнара абдрашитова", "гульнара архипова"),
]


def _is_confirmed_change(old_name: str, new_name: str) -> bool:
    return any(_name_close(old_name, co) and _name_close(new_name, cn)
               for co, cn in CONFIRMED_CHANGE_NAMES)


def _collapse_ws(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip())


def _strip_decorations(name: str) -> str:
    """Снять скобки/кавычки-оформление («(Анна Кондакова)» — альтернативный
    партнёр в PDF) и служебные символы."""
    return re.sub(r"[()«»\[\]]", " ", name or "").strip()


def _name_parts(name: str) -> tuple[str, str]:
    """(имя, фамилия); для одного токена фамилия = токен, имя = ""."""
    cleaned = _strip_decorations(name)
    parts = cleaned.split()
    if not parts:
        return "", ""
    if len(parts) == 1:
        return "", parts[0]
    return parts[0], parts[-1]


def _name_close(a: str, b: str) -> bool:
    """Имена «близки»: совпадение форм (канон+транслит+x→kh) ИЛИ lev ≤ 2 по
    транслит-формам. Транслит-lev нужен для кросс-скриптовых пар, где механический
    TRANSLIT_RU расходится с реальным написанием («Лемаева»→«lemaeva» против
    «Lemayeva», lev=1). Используется для разделения транслита и смены фамилии."""
    if not a or not b:
        return False
    if _name_forms(a) & _name_forms(b):
        return True
    a_tr = canonicalize(transliterate(canonicalize(a)))
    b_tr = canonicalize(transliterate(canonicalize(b)))
    return levenshtein(a_tr, b_tr) <= 2


def _is_case_only(a: str, b: str) -> bool:
    """Отличаются ТОЛЬКО регистром (пробелы схлопнуты)."""
    na, nb = _collapse_ws(a), _collapse_ws(b)
    return bool(na) and na != nb and na.lower() == nb.lower()


def _change_hint(old_name: str, new_name: str) -> str:
    """Подсказка для блока (решение всё равно за человеком); сравнение имён
    и фамилий — через _name_close (учитывает кросс-скриптовые варианты:
    «Yuliya»≈«Юлия», «Карасев»≈«Karasev»)."""
    o_first, o_last = _name_parts(old_name)
    n_first, n_last = _name_parts(new_name)
    first_close = _name_close(o_first, n_first)
    last_close = _name_close(o_last, n_last)
    if first_close and not last_close:
        return "смена фамилии (имя то же)"
    if last_close and first_close:
        return "похожее написание (вероятно транслит, не смена)"
    if last_close and not first_close:
        return "та же фамилия, другое имя — трансформат? ошибка?"
    return "имена различаются — возможна замена партнёра/ошибка"


def _pair_key(leader: str, follower: str) -> str:
    parts = [canonicalize(p) for p in (leader, follower) if p and p.strip()]
    return " / ".join(parts)


def _find_pdf_record(parsed: dict, pdf_name: str) -> dict | None:
    target = canonicalize(pdf_name)
    for table in parsed["tables"]:
        if table["kind"] != "main":
            continue
        for record in table["rows"]:
            if _pair_key(record.get("leader") or "",
                         record.get("follower") or "") == target:
                return record
    return None


def _anchor_lookup(record: dict, rows: list[dict]) -> tuple[str, str, str] | None:
    """(старое имя PDF, новое имя CSV, якорь-партнёр) при единственном кандидате."""
    leader = (record.get("leader") or "").strip()
    follower = (record.get("follower") or "").strip()
    found: set[tuple[str, str, str]] = set()
    for row in rows:
        comp = (row.get("competitor_name") or "").strip()
        part = (row.get("partner_name") or "").strip()
        d_leader = compare_names(leader, comp) if leader else None
        d_follower = compare_names(follower, part) if follower else None
        if d_leader and not d_follower and part and "*" not in part:
            found.add((follower, part, comp))
        elif d_follower and not d_leader and comp and "*" not in comp:
            found.add((leader, comp, follower))
    if len(found) == 1:
        old, new, anchor = found.pop()
        return old, new, anchor
    return None


def _split_persons(pdf_name: str) -> list[str]:
    return [p.strip() for p in (pdf_name or "").split("/") if p.strip()]


def _classify_change(person: str, cand: str) -> str:
    """Куда отнести расхождение имён: 'translit' (фамилия — вариант написания,
    тот же человек) / 'surname' (та же имя, иная фамилия — возможная смена) /
    'other' (различаются и имя, и фамилия — подозрительно, в смены с пометкой)."""
    p_first, p_last = _name_parts(person)
    n_first, n_last = _name_parts(cand)
    if _name_close(p_last, n_last):
        return "translit"
    if _name_close(p_first, n_first):
        return "surname"
    return "other"


def _best_candidate(person: str, candidates: list[str]) -> tuple[str, str] | None:
    """(degree, кандидат) — лучшее совпадение имени личности среди кандидатов."""
    best: tuple[str, str] | None = None
    for cand in candidates:
        deg = compare_names(person, cand)
        if deg and (best is None
                    or DEGREE_RANK[deg] < DEGREE_RANK[best[0]]):
            best = (deg, cand)
    return best


def _closest_cross_script(person: str, candidates: list[str]) -> str | None:
    """Ближайший по истинному lev кандидат с кросс-скриптовой близостью.

    Не первый попавшийся: старый next(...) ловил партнёра с ложной
    близостью (баг 2026-12-29: сентинел levenshtein от чужого порога —
    «Тимофей Ежов» матчился с «Elena Logashina», lev-фон 3 ≤ 4)."""
    best: str | None = None
    best_d: int | None = None
    for cand in candidates:
        if not _cross_script_degree(person, cand):
            continue
        d = min(levenshtein(a, b, limit=constants.CROSS_SCRIPT_FUZZY_MAX)
                for a in _variants(_canon_for_match(person))
                for b in _variants(_canon_for_match(cand)))
        if best_d is None or d < best_d:
            best, best_d = cand, d
    return best


class _BlockAccum:
    """Накопитель блоков: ключ → {pdf_name, csv_name Counter, счётчики}."""

    def __init__(self):
        self.items: dict[str, dict] = {}

    def add(self, key: str, pdf_name: str, csv_name: str, hint: str,
            round_id: str, year: int | None, event_id: str):
        block = self.items.get(key)
        if block is None:
            block = self.items[key] = {
                "group_key": key, "pdf_names": Counter(), "csv_names": Counter(),
                "hint": hint, "n_rows": 0, "rounds": set(), "years": set(),
                "events": set(),
            }
        if pdf_name:
            block["pdf_names"][pdf_name] += 1
        if csv_name:
            block["csv_names"][csv_name] += 1
        block["n_rows"] += 1
        block["rounds"].add(round_id)
        if year:
            block["years"].add(year)
        if event_id:
            block["events"].add(event_id)

    def finalize(self, recommendation: str) -> list[dict]:
        blocks = []
        for block in self.items.values():
            pdf_name = block["pdf_names"].most_common(1)[0][0] if block["pdf_names"] else ""
            csv_name = block["csv_names"].most_common(1)[0][0] if block["csv_names"] else ""
            years = sorted(block["years"])
            blocks.append({
                "group_key": block["group_key"], "pdf_name": pdf_name,
                "csv_name": csv_name, "hint": block["hint"],
                "n_rows": block["n_rows"], "n_rounds": len(block["rounds"]),
                "years": (f"{years[0]}–{years[-1]}" if len(years) > 1
                          else str(years[0]) if years else ""),
                "events": len(block["events"]),
                "recommendation": recommendation, "decision": "", "note": "",
            })
        blocks.sort(key=lambda b: (-b["n_rows"], b["pdf_name"]))
        for i, block in enumerate(blocks, start=1):
            block["group_id"] = i
        return blocks


def _load_old_decisions(path) -> dict[str, dict]:
    old: dict[str, dict] = {}
    if path.exists():
        with open(path, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                if row.get("group_key"):
                    old[row["group_key"]] = row
    return old


def _apply_decisions(blocks: list[dict], old: dict[str, dict]) -> None:
    for block in blocks:
        prior = old.get(block["group_key"])
        if not prior:
            continue
        decision = (prior.get("decision") or "").strip()
        if decision:
            block["decision"] = decision
            block["note"] = prior.get("note", "")


def build() -> tuple[list[dict], list[dict], list[dict], dict]:
    """(translit, surnames, unmatched блоки, статистика)."""
    if not REVIEW_CSV.exists():
        print(f"ОШИБКА: нет {REVIEW_CSV} — сначала: python -m src.pdf_match --review",
              file=sys.stderr)
        sys.exit(1)
    with open(REVIEW_CSV, encoding="utf-8", newline="") as fh:
        review_rows = list(csv.DictReader(fh))

    by_round: dict[str, list[dict]] = defaultdict(list)
    for row in review_rows:
        by_round[row["round_id"]].append(row)

    mapping = load_round_events()
    translit, surnames, unmatched = _BlockAccum(), _BlockAccum(), _BlockAccum()
    stats = {"total": len(review_rows), "case_only": 0, "exact_skipped": 0,
             "confirmed": 0, "no_pdf": 0, "orphan_persons": 0}

    for round_id, rows in sorted(by_round.items()):
        event_id, year = mapping.get(round_id, ("", ""))
        year_int = int(year) if year else None
        try:
            parsed = parse_round(round_id)
        except (OSError, ValueError):
            stats["no_pdf"] += len(rows)
            continue
        csv_rows = load_round_rows(event_id, round_id) if event_id else []

        for row in rows:
            pdf_name = row["pdf_name"]
            reason = row["reason"]
            candidates = [c.strip() for c in row["csv_candidates"].split(";")
                          if c.strip()]

            if reason in ("fuzzy", "ambiguous"):
                # разложение пары на личности: точное/регистр — не ревью,
                # транслит/нечёткое — блок на имя; подтверждённая смена — same.
                for person in _split_persons(pdf_name):
                    best = _best_candidate(person, candidates)
                    if best is None:
                        # нет compare-совпадения — кросс-скриптовая близость
                        # (транслит, не ловимый TRANSLIT_RU, или смена фамилии);
                        # берём БЛИЖАЙШЕГО, а не первого попавшегося
                        near = _closest_cross_script(person, candidates)
                        if near is None:
                            stats["orphan_persons"] += 1
                            continue
                        cls = _classify_change(person, near)
                        if cls == "translit":
                            translit.add(
                                f"translit|{canonicalize(person)}|{canonicalize(near)}",
                                person, near, "", round_id, year_int, event_id)
                        elif cls == "surname":
                            surnames.add(
                                f"surname|{canonicalize(person)}|{canonicalize(near)}",
                                person, near, _change_hint(person, near),
                                round_id, year_int, event_id)
                        else:
                            unmatched.add(
                                f"unmatched|{canonicalize(person)}|{canonicalize(near)}",
                                person, near, _change_hint(person, near),
                                round_id, year_int, event_id)
                        continue
                    degree, cand = best
                    if degree == "exact":
                        if _is_case_only(person, cand):
                            stats["case_only"] += 1
                        else:
                            stats["exact_skipped"] += 1
                        continue
                    translit.add(
                        f"translit|{canonicalize(person)}|{canonicalize(cand)}",
                        person, cand, "", round_id, year_int, event_id)
                continue

            # reason == "unmatched": якорь по партнёру (смена фамилии) или в unmatched
            record = _find_pdf_record(parsed, pdf_name)
            found = _anchor_lookup(record, csv_rows) if record is not None else None
            if found:
                old_name, new_name, _anchor = found
                cls = _classify_change(old_name, new_name)
                if cls == "translit":
                    translit.add(
                        f"translit|{canonicalize(old_name)}|{canonicalize(new_name)}",
                        old_name, new_name, "", round_id, year_int, event_id)
                elif cls == "surname":
                    surnames.add(
                        f"surname|{canonicalize(old_name)}|{canonicalize(new_name)}",
                        old_name, new_name, _change_hint(old_name, new_name),
                        round_id, year_int, event_id)
                else:
                    unmatched.add(
                        f"unmatched|{canonicalize(old_name)}|{canonicalize(new_name)}",
                        old_name, new_name, _change_hint(old_name, new_name),
                        round_id, year_int, event_id)
            else:
                unmatched.add(f"unmatched|{canonicalize(pdf_name)}|",
                              pdf_name, "", "", round_id, year_int, event_id)

    translit_blocks = translit.finalize("same")
    surname_blocks = surnames.finalize("?")
    unmatched_blocks = unmatched.finalize("?")

    _apply_decisions(translit_blocks, _load_old_decisions(TRANSLIT_CSV))
    _apply_decisions(surname_blocks, _load_old_decisions(SURNAMES_CSV))
    _apply_decisions(unmatched_blocks, _load_old_decisions(UNMATCHED_CSV))

    # подтверждённые смены фамилии — decision=same (даже если якорь не сработал)
    confirmed = 0
    for block in surname_blocks:
        if not block["decision"]:
            parts = block["group_key"].split("|")[1:3]
            if len(parts) == 2 and _is_confirmed_change_from_key(parts[0], parts[1]):
                block["decision"] = "same"
                block["note"] = "подтверждено пользователем 2026-12-28 (смена фамилии)"
                confirmed += 1
    stats["confirmed_blocks"] = confirmed
    stats["translit"] = len(translit_blocks)
    stats["surnames"] = len(surname_blocks)
    stats["unmatched"] = len(unmatched_blocks)
    return translit_blocks, surname_blocks, unmatched_blocks, stats


def _is_confirmed_change_from_key(canon_old: str, canon_new: str) -> bool:
    """Смена фамилии из строкового ключа блока (части уже канонизированы)."""
    return any(_name_close(canon_old, co) and _name_close(canon_new, cn)
               for co, cn in CONFIRMED_CHANGE_NAMES)


def _write_blocks(path, blocks: list[dict]) -> None:
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=BLOCK_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for block in blocks:
            writer.writerow({c: block.get(c, "") for c in BLOCK_COLUMNS})


def _print_section(title: str, blocks: list[dict], limit: int = 15) -> None:
    print(f"\n=== {title}: {len(blocks)} блоков ===")
    for block in blocks[:limit]:
        mark = f" [{block['decision'].upper()}]" if block["decision"] else ""
        print(f"  ×{block['n_rows']:>3} | {block['pdf_name'][:34]:<34} | "
              f"{block['csv_name'][:34]:<34} | {block['hint'][:34]}{mark}")
    if len(blocks) > limit:
        print(f"  … и ещё {len(blocks) - limit}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Ревью PDF↔CSV по уровням личностей: транслит / смены фамилий / unmatched")
    parser.parse_args()
    translit, surnames, unmatched, stats = build()
    _write_blocks(TRANSLIT_CSV, translit)
    _write_blocks(SURNAMES_CSV, surnames)
    _write_blocks(UNMATCHED_CSV, unmatched)

    print(f"Строк ревью: {stats['total']}")
    print(f"  автоодобрено «только регистр» (не попало в ревью): {stats['case_only']}")
    print(f"  точные совпадения пропущено: {stats['exact_skipped']}")
    print(f"  подтверждённых смен фамилии помечено same: {stats['confirmed_blocks']}")
    print(f"  сирот (нет кандидата и близости): {stats['orphan_persons']}")
    if stats["no_pdf"]:
        print(f"  без читающегося PDF: {stats['no_pdf']}")
    total_blocks = stats["translit"] + stats["surnames"] + stats["unmatched"]
    print(f"\nИТОГО блоков в ревью: {total_blocks} "
          f"(транслит {stats['translit']} / смены фамилий {stats['surnames']} / "
          f"unmatched {stats['unmatched']})")
    _print_section("ТРАНСЛИТ (кириллица↔латиница, одно имя)", translit)
    _print_section("СМЕНЫ ФАМИЛИЙ (якорь по партнёру)", surnames)
    _print_section("UNMATCHED (пара не нашлась)", unmatched, limit=8)
    print(f"\nСохранено:\n  {TRANSLIT_CSV}\n  {SURNAMES_CSV}\n  {UNMATCHED_CSV}")
    return 0


if __name__ == "__main__":
    sys.exit(main())