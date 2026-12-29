"""Датасет «судья × танцор» (итерация 16 PLAN.md).

Запуск самостоятельно:
    python -m src.judge_dataset            # отчёт-аудит (по умолчанию)
    python -m src.judge_dataset --build    # запись CSV

Что строится: для каждого танцора каждого конкурса — оценки всех судей:
  - ОТБОРЫ (prelims + semis, решение пользователя 2026-12-29): кто поставил
    yes/alt/no. JnJ — партнёр и партнёрша судятся отдельно (секции PDF
    «Партнеры»/«Партнерши» = «Leaders»/«Followers»); Strictly — пара судится
    целиком, оценка актуальна для каждого в паре;
  - ФИНАЛЫ: кто какое место поставил паре; место актуально для каждого
    в паре (решение пользователя 2026-12-29).

Примечание 1 (пользователь 2026-12-29): танцор есть в JSON-ростере конкурса
(rankings всех раундов), но отсутствует в PDF отборов этого конкурса — все
судьи панели конкурса ставят ему «no» (synthetic=1). Маски-сироты ростера
(«*******» без восстановления) — в аудит, личность не выдумываем.
Раунды без PDF (missing_pdfs.csv) — «no_data», строк не генерируем
(решение 2026-12-29: нет данных ≠ «нет»).

Шкалы читаются из легенды каждого PDF (10/4.x/0, 1/2/3, places) — не
хардкод. Оценка «4.3» → токен «4» → alt.

Выходы:
  data/processed/judge_verdicts.csv    — long-формат: одна оценка судьи
      одному танцору (строки synthetic=1 — фиктивные «нет» по примечанию 1;
      В СТАТИСТИКУ СУДЕЙ НЕ ПОПАДАЮТ);
  data/processed/judge_verdicts_viz.csv — компактная выжимка для витрины
      (итерация 18): 10 колонок блока «Судейство», synthetic — обычные
      строки «нет»; деплоится (Streamlit Cloud), полный датасет — нет;
  data/processed/judge_stats.csv       — статистика судей (отборы + финалы);
  data/needs_review_judge_persons.csv  — нерезолвленные имена / near-дубли
      судей (правило 5 AGENTS.md: не угадывать).

Личность = identity уровня отчёта (report.build_person_resolver: name_map +
needs_review.csv + name_aliases.csv). Резолюция PDF-имени: точный канон →
алиас → script-free индекс name_map (канон+транслит) → иначе needs_review.
Статистика судей накапливается ПО ЯЧЕЙКЕ (раунд × судья), а не по строкам
датасета: вердикт судьи один на оценку, даже если пара даёт две строки.
Ключ судьи = script-free имя; near-дубли (lev≤2) — в ревью, авто-слияния нет.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from src import constants
from src.dedupe import MASK_MARKER, canonicalize, levenshtein
from src.name_decisions import _strip_decorations
from src.pdf_parse import parse_round
from src.pdf_review import _script_free
from src.report import build_person_resolver

VERDICTS_CSV = constants.PROCESSED_DIR / "judge_verdicts.csv"
VIZ_VERDICTS_CSV = constants.PROCESSED_DIR / "judge_verdicts_viz.csv"
STATS_CSV = constants.PROCESSED_DIR / "judge_stats.csv"
PERSONS_REVIEW_CSV = constants.DATA_DIR / "needs_review_judge_persons.csv"
# Ревью near-дублей имён судей (lev≤2 по script-free формам, правило 5
# AGENTS.md — не угадывать): name_a/name_b = script-free ключи.
JUDGES_REVIEW_CSV = constants.DATA_DIR / "needs_review_judges.csv"
# Таблица кодов судей событий, где в PDF имён нет (Shooba Dooba 2018):
# пользователь заполняет judge_name — при следующем --build имена
# подставляются в датасет (event_id → {judge_code: judge_name}).
CODE_NAMES_CSV = constants.DATA_DIR / "needs_review_judge_codes.csv"

# Компактная выжимка для витрины (Streamlit Cloud): только колонки блока
# «Судейство» карточки участника (~10–12 МБ вместо 36 МБ полного датасета);
# synthetic-«нет» — обычные строки (решение пользователя 2026-12-29:
# «синтетические нет — это такие же нет»). judge_key — ключ дедупликации
# имён судей (script-free или code:<код>), judge_name — каноническое отображение.
VIZ_COLUMNS = ["person_canon", "event_id", "contest_name", "contest_canonical",
               "round_id",
               "round_kind", "judge_code", "judge_key", "judge_name",
               "verdict_norm", "row_result_norm", "n_couples"]

VERDICT_COLUMNS = ["event_id", "event_name", "year", "contest_name",
                   "contest_canonical",
                   "division_type", "round_id", "round_name", "round_kind",
                   "section_role", "person_raw", "person_canon", "judge_code",
                   "judge_name", "judge_key", "judge_display", "scale",
                   "verdict_raw", "verdict_norm",
                   "row_result_raw", "row_result_norm", "n_couples",
                   "synthetic"]
STATS_COLUMNS = ["judge_key", "judge_name", "n_events", "n_yes", "n_alt",
                 "n_no", "n_sel", "yes_rate", "n_final_rounds", "n_places",
                 "mean_place", "mean_norm_place"]
REVIEW_COLUMNS = ["kind", "event_id", "round_id", "raw_name", "detail",
                  "n_seen"]
JUDGE_REVIEW_COLUMNS = ["name_a", "name_b", "verdicts_a", "verdicts_b",
                        "recommendation", "decision", "note"]
CODE_TABLE_COLUMNS = ["event_id", "judge_code", "n_verdicts", "contests",
                      "candidates", "judge_name", "note"]

SELECTION_KINDS = ("prelim", "semi")


def _load_ru_events() -> dict[str, dict]:
    """event_id → строка events.csv только страны EVENT_COUNTRY (правило 0)."""
    events = {}
    with open(constants.PROCESSED_DIR / "events.csv", encoding="utf-8",
              newline="") as fh:
        for row in csv.DictReader(fh):
            if row.get("country") == constants.EVENT_COUNTRY:
                events[row["event_id"]] = row
    return events


def _iter_contests(node):
    """Рекурсивный обход JSON: конкурсы (contestName + rounds)."""
    if isinstance(node, dict):
        if "contestName" in node and isinstance(node.get("rounds"), list):
            yield node
            return
        for value in node.values():
            yield from _iter_contests(value)
    elif isinstance(node, list):
        for value in node:
            yield from _iter_contests(value)


def _load_contests(events: dict[str, dict]) -> list[dict]:
    """Все конкурсы RU-событий из raw JSON: метаданные + раунды + rankings."""
    contests = []
    for event_id, event in sorted(events.items()):
        path = constants.RAW_DIR / constants.ENDPOINT_EVENT_RESULTS / f"{event_id}.json"
        if not path.exists():
            continue
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        for contest in _iter_contests(data):
            rounds = []
            for rnd in contest["rounds"] or []:
                rounds.append({
                    "round_id": str(rnd.get("roundId", "")),
                    "round_name": rnd.get("roundName", ""),
                    "has_link": bool(rnd.get("scoresLink")),
                    "rankings": rnd.get("rankings") or [],
                })
            contests.append({
                "event_id": event_id,
                "event_name": event.get("name", ""),
                "year": event.get("year", ""),
                "contest_name": contest.get("contestName", ""),
                "division_type": contest.get("divisionType", ""),
                "rounds": rounds,
            })
    return contests


def _load_person_indexes():
    """(script_free-индекс name_map, множество канонов, алиасы raw→target)."""
    index: dict[str, set[str]] = defaultdict(set)
    canon_set: set[str] = set()
    with open(constants.PROCESSED_DIR / "name_map.csv", encoding="utf-8",
              newline="") as fh:
        for row in csv.DictReader(fh):
            canon = row["canonical_name"]
            canon_set.add(canon)
            for name in (row["raw_name"], canon):
                index[_script_free(name)].add(canon)
    aliases: dict[str, str] = {}
    aliases_path = constants.PROCESSED_DIR / "name_aliases.csv"
    if aliases_path.exists():
        with open(aliases_path, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                raw = canonicalize(row.get("raw_name", ""))
                if raw and row.get("canonical_name"):
                    aliases[raw] = row["canonical_name"]
    return index, canon_set, aliases


def _resolve_canon(name: str, index, canon_set, aliases, find=None):
    """PDF/JSON-имя → (канон, метод) или (None, причина). Маски — отдельно.

    Ступени: точный канон → алиас → script-free индекс → перестановка
    порядка слов («(Aleksandrovich Oksana)» в Pro-Am PDF = «Оксана
    Александрович») → lev≤2 по ключам индекса (единственное совпадение).
    Диакритика снимается в _script_free (NFKD).

    find — union-find отчёта (report.build_person_resolver): если несколько
    канон-хитов сходятся в одну личность (слияние decision=same), это НЕ
    ambiguity, а резолв (иначе «екатерина горяная»/«ekaterina goryanaya»
    давали ложный ambiguous и ложный synthetic — грабля 2026-12-29)."""
    cleaned = _strip_decorations(name)
    canon = canonicalize(cleaned)
    if not canon:
        return None, "empty"
    if MASK_MARKER in canon or "*" in canon:
        return None, "masked"
    candidates = [canon]
    tokens = canon.split()
    if len(tokens) == 2:
        candidates.append(f"{tokens[1]} {tokens[0]}")
    for cand in candidates:
        if cand in canon_set:
            return cand, "exact"
    for cand in candidates:
        if cand in aliases:
            return aliases[cand], "alias"
    for cand in candidates:
        hits = index.get(_script_free(cand))
        if hits:
            if len(hits) == 1:
                return next(iter(hits)), "script_free"
            if find is not None:
                roots = {find(h) for h in hits}
                if len(roots) == 1:
                    return next(iter(hits)), "script_free_merged"
            return None, "ambiguous:" + "|".join(sorted(hits))
    # lev≤2 по ключам индекса — только если всё выше провалилось
    key = _script_free(candidates[0])
    best: str | None = None
    ambiguous: set[str] = set()
    for kkey in index:
        if abs(len(kkey) - len(key)) > 2:
            continue
        if levenshtein(kkey, key, limit=2) <= 2:
            hits = index[kkey]
            if len(hits) > 1:
                ambiguous.update(hits)
            elif best is None:
                best = next(iter(hits))
            elif best not in hits:
                ambiguous.add(best)
                ambiguous.update(hits)
                best = None
    if ambiguous:
        if find is not None:
            roots = {find(h) for h in ambiguous}
            if len(roots) == 1:
                return next(iter(ambiguous)), "lev_merged"
        return None, "ambiguous_lev:" + "|".join(sorted(ambiguous))
    if best:
        return best, "lev"
    return None, "unresolved"


def _legend_tokens(legend):
    """(yes, alt, no) — ведущие цифры значений легенды («4.x»→«4»)."""
    if not legend:
        return None

    def tok(value):
        m = re.match(r"(\d+)", str(value or "").strip())
        return m.group(1) if m else None

    return tok(legend.get("yes")), tok(legend.get("alt")), tok(legend.get("no"))


def _scale_label(legend, kind: str) -> str:
    if kind == "final":
        return "places"
    if not legend:
        return ""
    return "/".join(str(legend.get(k, "?")) for k in ("yes", "alt", "no"))


def _result_norm(raw: str | None, kind: str) -> str:
    """Исход строки → callback/alt/no/place. «не выходит» проверять ПЕРВЫМ
    (содержит «след» — грабля итерации 14)."""
    if not raw:
        return ""
    if kind == "final":
        return f"place:{raw}"
    low = raw.lower()
    if "не выход" in low:
        return "no"
    if "альт" in low or "alt" in low:
        return "alt"
    if "след" in low or "callback" in low:
        return "callback"
    return "other"


class _Audit:
    """Счётчики и примеры аномалий (не молча глотаем — правило 4 AGENTS.md)."""

    def __init__(self):
        self.counters: Counter = Counter()
        self.examples: dict[str, list[str]] = defaultdict(list)
        self.errors: list[str] = []

    def bump(self, name: str, example: str = "") -> None:
        self.counters[name] += 1
        if example and len(self.examples[name]) < 10:
            self.examples[name].append(example)


def _parse_pdf(round_id: str, audit: _Audit):
    """parse_round с сбором ошибок; None — PDF нет/не разобран."""
    try:
        return parse_round(round_id)
    except FileNotFoundError:
        audit.bump("pdf_missing")
        return None
    except Exception as exc:  # битый PDF — в аудит и код возврата
        audit.errors.append(f"раунд {round_id}: {type(exc).__name__}: {exc}")
        return None


def _load_code_names() -> dict[str, dict[str, str]]:
    """event_id → {judge_code: judge_name} из ЗАПОЛНЕНОЙ таблицы кодов
    (needs_review_judge_codes.csv): для событий, где в PDF имён судей нет."""
    table: dict[str, dict[str, str]] = {}
    if not CODE_NAMES_CSV.exists():
        return table
    with open(CODE_NAMES_CSV, encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            event_id = (row.get("event_id") or "").strip()
            code = (row.get("judge_code") or "").strip()
            name = (row.get("judge_name") or "").strip()
            if event_id and code and name:
                table.setdefault(event_id, {})[code] = name
    return table


def _load_contest_map() -> dict[str, str]:
    """raw_contest_name → contest_canonical из contest_map.csv (итерация 9:
    дедупликация написаний конкурсов + решения needs_review_contests).
    Покрытие contest_name датасета судей проверено 2026-12-29: 139/139 —
    точное строковое совпадение; непокрытые — в аудит (contest_canonical="")."""
    mapping: dict[str, str] = {}
    path = constants.PROCESSED_DIR / "contest_map.csv"
    if path.exists():
        with open(path, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                raw = row.get("raw_contest_name")
                canon = row.get("contest_canonical")
                if raw and canon:
                    mapping[raw] = canon
    return mapping


def build():
    """(вердикты, статистика, ревью-строки, ревью судей, таблица кодов, аудит).

    Детерминированная сборка. Дедупликация имён судей (2026-12-29):
    script-free ключ — детерминированная личность (кириллица↔латиница, ё/е,
    регистр); near-пары (lev≤2 + стражи частей) — в needs_review_judges.csv
    (правило 5 AGENTS.md: не угадывать), decision=same сливает ключи
    (union-find), отображение = самое частое сырое имя группы."""
    audit = _Audit()
    events = _load_ru_events()
    contests = _load_contests(events)
    index, canon_set, aliases = _load_person_indexes()
    find, _, _ = build_person_resolver()
    code_names_by_event = _load_code_names()
    # канон конкурса (итерация 19): фильтр «только рейтинговые» карточки
    contest_map = _load_contest_map()
    for contest in contests:
        contest["contest_canonical"] = contest_map.get(contest["contest_name"], "")
        if not contest["contest_canonical"]:
            audit.bump("contest_unmapped",
                       contest["contest_name"][:40])

    verdicts: list[dict] = []
    review: dict[tuple, dict] = {}
    judge_names: dict[str, Counter] = defaultdict(Counter)
    judge_events: dict[str, set] = defaultdict(set)
    judge_sel: dict[str, Counter] = defaultdict(Counter)
    judge_final: dict[str, dict] = defaultdict(
        lambda: {"places": 0, "sum_place": 0.0, "sum_norm": 0.0})
    final_rounds: dict[str, set] = defaultdict(set)
    sel_persons_by_contest: dict[tuple, set] = defaultdict(set)
    panel_by_contest: dict[tuple, dict] = {}

    def add_review(kind: str, event_id: str, round_id: str, raw: str,
                   detail: str = "") -> None:
        key = (kind, event_id, round_id, raw, detail)
        if key in review:
            review[key]["n_seen"] += 1
        else:
            review[key] = {"kind": kind, "event_id": event_id,
                           "round_id": round_id, "raw_name": raw,
                           "detail": detail, "n_seen": 1}

    def resolve(name: str, event_id: str, round_id: str, kind: str) -> str:
        """Имя → person-канон (identity отчёта); сбои — в ревью/аудит."""
        canon, method = _resolve_canon(name, index, canon_set, aliases, find)
        if canon is None:
            if method == "masked":
                audit.bump(f"masked_{kind}")
            elif method.startswith("ambiguous"):
                audit.bump("person_ambiguous")
                add_review("person_ambiguous", event_id, round_id, name, method)
            else:
                audit.bump(f"person_{method}")
                add_review(f"person_{method}", event_id, round_id, name)
            return ""
        if method in ("lev", "lev_merged"):
            # lev≤2-резолв — «не угадывать» в молчку: счётчик + примеры в аудит
            audit.bump("resolved_by_lev", f"{name!r}->{canon!r}")
        return find(canon)

    for contest in contests:
        ckey = (contest["event_id"], contest["contest_name"])
        for rnd in contest["rounds"]:
            rid = rnd["round_id"]
            if not rid:
                continue
            pdf_path = (constants.RAW_DIR / constants.ENDPOINT_ROUNDSCORES
                        / f"{rid}.pdf")
            if not pdf_path.exists():
                if rnd["has_link"]:
                    audit.bump("round_no_pdf", rid)
                continue
            parsed = _parse_pdf(rid, audit)
            if parsed is None:
                continue
            kind = parsed["kind"]
            if kind not in ("prelim", "semi", "final"):
                audit.bump("round_kind_unknown", rid)
                continue
            audit.bump(f"parsed_{kind}", rid)
            legend = parsed.get("legend")
            tokens = _legend_tokens(legend)
            scale = _scale_label(legend, kind)
            judges_map = {j["code"]: j["name"] for j in parsed.get("judges", [])}
            if not judges_map:
                audit.bump("round_no_judges", rid)
            # таблица кодов (needs_review_judge_codes.csv): имена судей для
            # событий, где PDF их не печатает (Shooba Dooba 2018). Имя из PDF
            # приоритетнее; конфликт — в аудит, не молча.
            for code, filled in code_names_by_event.get(contest["event_id"], {}).items():
                pdf_name = (judges_map.get(code) or "").strip()
                if not pdf_name:
                    judges_map[code] = filled
                    audit.bump("judge_code_name_applied",
                               f"{contest['event_id']}:{code}")
                elif pdf_name != filled.strip():
                    audit.bump("judge_code_name_conflict",
                               f"{contest['event_id']}:{code}: "
                               f"PDF={pdf_name!r} таблица={filled!r}")
            main_tables = [t for t in parsed["tables"] if t["kind"] == "main"]
            n_couples = sum(len(t["rows"]) for t in main_tables)

            for table in main_tables:
                # у секций JnJ-отборов свои панели судей — коды строки берём
                # из её таблицы, а не из раунда целиком
                table_codes = table.get("judge_codes") or sorted(judges_map)
                for row in table["rows"]:
                    role = row.get("role", "UNKNOWN")
                    if role == "UNKNOWN":
                        audit.bump("role_unknown",
                                   f"{rid}:{(row.get('name_raw') or '')[:30]}")
                    if role == "COUPLE":
                        raw_names = [row.get("leader") or "",
                                     row.get("follower") or ""]
                    else:
                        single = (row.get("leader")
                                  or row.get("follower") or "").strip()
                        raw_names = [single] if single else []
                    person_pairs = []
                    for name in raw_names:
                        if not name:
                            continue
                        person = resolve(name, contest["event_id"], rid, kind)
                        if person:
                            person_pairs.append((name, person))
                    if not person_pairs:
                        audit.bump("row_no_person", rid)
                    if kind in SELECTION_KINDS:
                        for _, person in person_pairs:
                            sel_persons_by_contest[ckey].add(person)
                        for code in table_codes:
                            name = judges_map.get(code, "")
                            jkey = _script_free(name) if name else f"code:{code}"
                            panel_by_contest.setdefault(ckey, {})[jkey] = (code, name)
                    row_result_raw = (row.get("result") or {}).get("raw") or ""
                    row_result = _result_norm(row_result_raw, kind)
                    if row_result == "other":
                        audit.bump("result_other", f"{rid}:{row_result_raw[:30]}")

                    for code in sorted(table_codes):
                        jname = judges_map.get(code, "") or ""
                        cell = (row.get("scores") or {}).get(code)
                        if cell is None:
                            audit.bump("judge_cell_missing", rid)
                            continue
                        raw = cell.get("raw")
                        if raw is None:
                            continue
                        place = None
                        if kind == "final":
                            place = cell.get("place")
                            if place is None:
                                audit.bump("final_place_missing", rid)
                                continue
                            vnorm = f"place:{int(place)}"
                        else:
                            if tokens is None:
                                audit.bump("legend_missing", rid)
                                continue
                            token = str(raw).split(".")[0]
                            yes, alt, no = tokens
                            if token == yes:
                                vnorm = "yes"
                            elif token == alt:
                                vnorm = "alt"
                            elif token == no:
                                vnorm = "no"
                            else:
                                audit.bump("verdict_token_unknown",
                                           f"{rid}:{raw}/{yes},{alt},{no}")
                                continue
                        # статистика — ОДИН РАЗ на ячейку (раунд × судья),
                        # не на строку датасета (пара = 2 строки)
                        jkey = _script_free(jname) if jname else f"code:{code}"
                        if jname:
                            judge_names[jkey][jname] += 1
                        judge_events[jkey].add(contest["event_id"])
                        if kind in SELECTION_KINDS:
                            judge_sel[jkey][vnorm] += 1
                        else:
                            jf = judge_final[jkey]
                            jf["places"] += 1
                            jf["sum_place"] += float(place)
                            jf["sum_norm"] += (float(place) / n_couples
                                               if n_couples else 0.0)
                            final_rounds[jkey].add(rid)
                        for name, person in person_pairs:
                            verdicts.append({
                                "event_id": contest["event_id"],
                                "event_name": contest["event_name"],
                                "year": contest["year"],
                                "contest_name": contest["contest_name"],
                                "contest_canonical": contest["contest_canonical"],
                                "division_type": contest["division_type"],
                                "round_id": rid, "round_name": rnd["round_name"],
                                "round_kind": kind, "section_role": role,
                                "person_raw": name, "person_canon": person,
                                "judge_code": code, "judge_name": jname,
                                "scale": scale, "verdict_raw": str(raw),
                                "verdict_norm": vnorm,
                                "row_result_raw": row_result_raw,
                                "row_result_norm": row_result,
                                "n_couples": n_couples, "synthetic": "0",
                            })

    # ---- synthetic «нет» (примечание 1) + ростер ---------------------------
    # synthetic-личности с реальными местами в финалах того же конкурса —
    # аудитующий сигнал: танцор competition, но в PDF отборов его нет
    final_persons_by_contest: dict[tuple, set] = defaultdict(set)
    for v in verdicts:
        if v["round_kind"] == "final" and v["person_canon"]:
            final_persons_by_contest[(v["event_id"], v["contest_name"])].add(
                v["person_canon"])

    synthetic_rows = 0
    for contest in contests:
        ckey = (contest["event_id"], contest["contest_name"])
        roster: set[str] = set()
        for rnd in contest["rounds"]:
            for entry in rnd["rankings"]:
                for field in ("competitorName", "partnerName"):
                    value = (entry.get(field) or "").strip()
                    if not value:
                        continue
                    person = resolve(value, contest["event_id"], "roster",
                                     "roster")
                    if person:
                        roster.add(person)
        absent = roster - sel_persons_by_contest.get(ckey, set())
        if not absent:
            continue
        panel = panel_by_contest.get(ckey, {})
        if not panel:
            audit.bump("synthetic_no_panel",
                       f"{contest['event_id']}:{contest['contest_name'][:30]}")
            audit.counters["synthetic_persons_no_panel"] += len(absent)
            continue
        for person in sorted(absent):
            if person in final_persons_by_contest.get(ckey, ()):
                audit.bump("synthetic_person_in_finals",
                           f"{contest['event_id']}:{contest['contest_name'][:25]}:{person}")
            for jkey, (code, jname) in sorted(panel.items()):
                verdicts.append({
                    "event_id": contest["event_id"],
                    "event_name": contest["event_name"],
                    "year": contest["year"],
                    "contest_name": contest["contest_name"],
                    "contest_canonical": contest["contest_canonical"],
                    "division_type": contest["division_type"],
                    "round_id": "",
                    "round_name": "(synthetic: нет в PDF отборов конкурса)",
                    "round_kind": "synthetic", "section_role": "",
                    "person_raw": "", "person_canon": person,
                    "judge_code": code, "judge_name": jname,
                    "scale": "", "verdict_raw": "", "verdict_norm": "no",
                    "row_result_raw": "", "row_result_norm": "",
                    "n_couples": "", "synthetic": "1",
                })
                synthetic_rows += 1
    audit.counters["synthetic_rows"] = synthetic_rows

    # ---- дедупликация имён судей (2026-12-29) -------------------------------
    # script-free ключ — детерминированная личность («Ilmira Galieva» =
    # «Ильмира Галиева»: кириллица↔латиница, ё/е, регистр). near-пары (lev≤2
    # + стражи частей: 2 токена по ≥3 симв.) — НЕ угадываем (правило 5
    # AGENTS.md), а пишем в needs_review_judges.csv (recommendation=same);
    # decision=same сливает ключи union-find'ом, отображение группы = самое
    # частое сырое имя (при равенстве — лексикографически, детерминированно).
    named_keys = {k: v for k, v in judge_names.items()
                  if not k.startswith("code:")}
    key_total = {k: sum(v.values()) for k, v in named_keys.items()}

    near_pairs: list[tuple[str, str]] = []
    keys_sorted = sorted(named_keys)
    for i, a in enumerate(keys_sorted):
        for b in keys_sorted[i + 1:]:
            if abs(len(a) - len(b)) > 2:
                continue
            if levenshtein(a, b, limit=2) > 2:
                continue
            at, bt = a.split(), b.split()
            if len(at) != 2 or len(bt) != 2 or len(at[0]) < 3 or len(at[1]) < 3:
                continue
            same_surname = at[1] == bt[1]
            first_close = levenshtein(at[0], bt[0], limit=2) <= 2
            surname_lev = levenshtein(at[1], bt[1], limit=2) <= 2
            if ((same_surname and first_close)
                    or (at[0] == bt[0] and surname_lev)
                    or levenshtein(a, b, limit=2) <= 1):
                near_pairs.append((a, b))

    old_judge_decisions: dict[tuple[str, str], dict] = {}
    if JUDGES_REVIEW_CSV.exists():
        with open(JUDGES_REVIEW_CSV, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                ka = (row.get("name_a") or "").strip()
                kb = (row.get("name_b") or "").strip()
                if ka and kb:
                    old_judge_decisions[tuple(sorted((ka, kb)))] = row

    judge_review_rows: list[dict] = []
    for a, b in near_pairs:
        prev = old_judge_decisions.get(tuple(sorted((a, b))), {})
        judge_review_rows.append({
            "name_a": a, "name_b": b,
            "verdicts_a": key_total.get(a, 0),
            "verdicts_b": key_total.get(b, 0),
            "recommendation": "same",
            "decision": (prev.get("decision") or "").strip(),
            "note": prev.get("note", ""),
        })

    jparent: dict[str, str] = {}

    def jfind(x: str) -> str:
        jparent.setdefault(x, x)
        root = x
        while jparent[root] != root:
            root = jparent[root]
        while jparent[x] != root:
            jparent[x], x = root, jparent[x]
        return root

    applied_merges = 0
    for row in judge_review_rows:
        if (row.get("decision") or "").strip().lower() == "same":
            ra, rb = jfind(row["name_a"]), jfind(row["name_b"])
            if ra != rb:
                jparent[ra] = rb
            applied_merges += 1
    audit.counters["judge_keys_script_free"] = len(named_keys)
    audit.counters["judge_name_pairs_review"] = len(judge_review_rows)
    audit.counters["judge_name_merges_applied"] = applied_merges

    raw_by_root: dict[str, Counter] = defaultdict(Counter)
    for k, cnt in named_keys.items():
        raw_by_root[jfind(k)].update(cnt)
    display_by_root = {
        root: sorted(cnt.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        for root, cnt in raw_by_root.items()
    }

    for v in verdicts:
        jn = (v.get("judge_name") or "").strip()
        if jn:
            root = jfind(_script_free(jn))
            v["judge_key"] = root
            v["judge_display"] = display_by_root.get(root, jn)
        else:
            v["judge_key"] = f"code:{v.get('judge_code', '')}"
            v["judge_display"] = ""

    # ---- таблица кодов событий без имён судей в PDF --------------------------
    code_table_rows = _build_code_table(verdicts)

    # ---- статистика судей ---------------------------------------------------
    # «Зрительское Голосование» (код «зр») — не судья: в вердиктах остаётся,
    # в статистику судей и топ-3 не попадает (решение 2026-12-29, грабля
    # датасета: попадало в топ-3 «худших»). Ключи — root'ы дедупликации.
    merged: dict[str, dict] = {}
    all_keys = set(judge_names) | set(judge_sel) | set(judge_final)
    for jkey in all_keys:
        root = jfind(jkey)
        m = merged.setdefault(root, {"sel": Counter(), "places": 0,
                                     "sum_place": 0.0, "sum_norm": 0.0,
                                     "events": set(), "rounds": set()})
        m["sel"].update(judge_sel.get(jkey, Counter()))
        fin = judge_final.get(jkey)
        if fin:
            m["places"] += fin["places"]
            m["sum_place"] += fin["sum_place"]
            m["sum_norm"] += fin["sum_norm"]
        m["events"].update(judge_events.get(jkey, ()))
        m["rounds"].update(final_rounds.get(jkey, ()))
    stats = []
    for root in sorted(merged):
        m = merged[root]
        n_yes = m["sel"].get("yes", 0)
        n_alt = m["sel"].get("alt", 0)
        n_no = m["sel"].get("no", 0)
        n_sel = n_yes + n_alt + n_no
        name_display = display_by_root.get(root, "")
        if "зрительск" in name_display.lower():
            audit.bump("audience_excluded_from_stats", name_display)
            continue
        stats.append({
            "judge_key": root, "judge_name": name_display,
            "n_events": len(m["events"]),
            "n_yes": n_yes, "n_alt": n_alt, "n_no": n_no, "n_sel": n_sel,
            "yes_rate": f"{n_yes / n_sel:.3f}" if n_sel else "",
            "n_final_rounds": len(m["rounds"]),
            "n_places": m["places"],
            "mean_place": (f"{m['sum_place'] / m['places']:.2f}"
                           if m["places"] else ""),
            "mean_norm_place": (f"{m['sum_norm'] / m['places']:.3f}"
                                if m["places"] else ""),
        })

    verdicts.sort(key=lambda v: (v["event_id"], str(v["year"]), v["contest_name"],
                                 v["round_id"], v["round_kind"], v["person_canon"],
                                 v["person_raw"], v["judge_code"], v["judge_key"]))
    review_rows = sorted(review.values(),
                         key=lambda r: (r["kind"], r["raw_name"],
                                        r["event_id"], r["round_id"]))
    return verdicts, stats, review_rows, judge_review_rows, code_table_rows, audit


def _top3(stats: list[dict], reverse: bool) -> list[dict]:
    ranked = [s for s in stats if s["n_places"] and s["mean_norm_place"]]
    return sorted(ranked, key=lambda s: float(s["mean_norm_place"]),
                  reverse=reverse)[:3]


def _report(verdicts, stats, review_rows, audit) -> None:
    kinds = Counter(v["round_kind"] for v in verdicts)
    vnorm = Counter(v["verdict_norm"] for v in verdicts
                    if v["round_kind"] in SELECTION_KINDS)
    persons = {v["person_canon"] for v in verdicts if v["person_canon"]}
    print(f"Вердиктов всего: {len(verdicts)} — по типам раундов: {dict(kinds)}")
    print(f"Отборы (вердикты): {dict(vnorm)}")
    print(f"Личностей в датасете: {len(persons)}; synthetic-строк: "
          f"{audit.counters['synthetic_rows']}")
    print(f"Судей в статистике: {len(stats)}; ревью-строк: {len(review_rows)}")
    print("\n=== Аудит ===")
    for name in sorted(audit.counters):
        if name == "synthetic_rows":
            continue
        ex = audit.examples.get(name, [])
        suffix = f"  примеры: {ex[:3]}" if ex else ""
        print(f"  {name}: {audit.counters[name]}{suffix}")
    if audit.errors:
        print(f"\nОШИБКИ разбора ({len(audit.errors)}) — запуск считается упавшим:")
        for err in audit.errors[:20]:
            print(f"  {err}")
    best = _top3(stats, reverse=False)
    worst = _top3(stats, reverse=True)
    print("\n=== Топ-3 «лучше всех» (мин. среднее нормированное место) ===")
    for s in best:
        print(f"  {(s['judge_name'] or s['judge_key']):<30} places={s['n_places']:>4} "
              f"rounds={s['n_final_rounds']:>3} mean_norm={s['mean_norm_place']} "
              f"yes_rate={s['yes_rate']}")
    print("=== Топ-3 «хуже всех» (макс. среднее нормированное место) ===")
    for s in worst:
        print(f"  {(s['judge_name'] or s['judge_key']):<30} places={s['n_places']:>4} "
              f"rounds={s['n_final_rounds']:>3} mean_norm={s['mean_norm_place']} "
              f"yes_rate={s['yes_rate']}")


def _write(path: Path, rows: list[dict], columns: list[str]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(path)


def _build_code_table(verdicts: list[dict]) -> list[dict]:
    """Таблица кодов судей для событий, где PDF не печатает имена
    (Shooba Dooba 2018 — итерация 18/PLAN.md).

    Строки: (event_id, judge_code) текущих безымянных вердиктов + строки старой
    таблицы (заполненные пользователем judge_name/note СОХРАНЯЮТСЯ между
    пересборками). candidates — дедуплицированные имена судей с этим кодом в
    ДРУГИХ событиях (топ-3 со счётчиками): коды судей стабильны между
    событиями (скилет имени), поэтому кандидаты — подсказка для заполнения.
    """
    stats_by_code: dict[tuple[str, str], dict] = {}
    cand_by_code_event: dict[tuple[str, str], Counter] = defaultdict(Counter)
    nameless_pairs: set[tuple[str, str]] = set()
    for v in verdicts:
        code = (v.get("judge_code") or "").strip()
        eid = v.get("event_id", "")
        if not code:
            continue
        st = stats_by_code.setdefault((eid, code),
                                      {"n": 0, "contests": Counter()})
        st["n"] += 1
        st["contests"][v.get("contest_name", "")] += 1
        disp = (v.get("judge_display") or "").strip()
        if disp:
            cand_by_code_event[(code, eid)][disp] += 1
        else:
            nameless_pairs.add((eid, code))

    old_rows: dict[tuple[str, str], dict] = {}
    if CODE_NAMES_CSV.exists():
        with open(CODE_NAMES_CSV, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                key = ((row.get("event_id") or "").strip(),
                       (row.get("judge_code") or "").strip())
                if all(key):
                    old_rows[key] = row

    rows = []
    for key in sorted(nameless_pairs | set(old_rows)):
        eid, code = key
        st = stats_by_code.get(key)
        old = old_rows.get(key, {})
        cands: Counter = Counter()
        for (c2, e2), cnt in cand_by_code_event.items():
            if c2 == code and e2 != eid:
                cands.update(cnt)
        cand_str = "; ".join(
            f"{name} ({n}×)" for name, n in
            sorted(cands.items(), key=lambda kv: (-kv[1], kv[0]))[:3])
        rows.append({
            "event_id": eid,
            "judge_code": code,
            "n_verdicts": st["n"] if st else old.get("n_verdicts", ""),
            "contests": (", ".join(f"{c} ({n})"
                                   for c, n in st["contests"].most_common())
                         if st else old.get("contests", "")),
            "candidates": cand_str,
            "judge_name": old.get("judge_name", ""),
            "note": old.get("note", ""),
        })
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Датасет «судья × танцор»: judge_verdicts.csv + judge_stats.csv "
                    "+ judge_verdicts_viz.csv (выжимка для витрины)")
    parser.add_argument("--build", action="store_true",
                        help="записать CSV (иначе только отчёт-аудит)")
    args = parser.parse_args()
    verdicts, stats, review_rows, judge_review_rows, code_table_rows, audit = build()
    _report(verdicts, stats, review_rows, audit)
    if args.build:
        _write(VERDICTS_CSV, verdicts, VERDICT_COLUMNS)
        viz_rows = []
        for v in verdicts:
            row = {c: v.get(c, "") for c in VIZ_COLUMNS}
            row["judge_name"] = v.get("judge_display", "")
            viz_rows.append(row)
        _write(VIZ_VERDICTS_CSV, viz_rows, VIZ_COLUMNS)
        _write(STATS_CSV, stats, STATS_COLUMNS)
        if review_rows:
            _write(PERSONS_REVIEW_CSV, review_rows, REVIEW_COLUMNS)
        if judge_review_rows:
            _write(JUDGES_REVIEW_CSV, judge_review_rows, JUDGE_REVIEW_COLUMNS)
        if code_table_rows:
            _write(CODE_NAMES_CSV, code_table_rows, CODE_TABLE_COLUMNS)
        print(f"\nСохранено:\n  {VERDICTS_CSV} ({len(verdicts)})"
              f"\n  {STATS_CSV} ({len(stats)})"
              f"\n  {VIZ_VERDICTS_CSV} ({len(viz_rows)})")
        if review_rows:
            print(f"  {PERSONS_REVIEW_CSV} ({len(review_rows)})")
        if judge_review_rows:
            print(f"  {JUDGES_REVIEW_CSV} ({len(judge_review_rows)})")
        if code_table_rows:
            print(f"  {CODE_NAMES_CSV} ({len(code_table_rows)})")
    else:
        print("\n(отчёт; для записи: --build)")
    return 1 if audit.errors else 0


if __name__ == "__main__":
    sys.exit(main())