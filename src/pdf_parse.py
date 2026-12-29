"""Парсинг PDF раундов danceconvention.net (итерация 14 PLAN.md).

Запуск самостоятельно:
    python -m src.pdf_parse --round 301126706     # разбор одного PDF → JSON
    python -m src.pdf_parse --audit [--limit N]   # аудит: аномалии по кэшу PDF

Два типа PDF (аудит 2026-12-28):
    ОТБОРЫ («… Prelims»): строка = участник, колонки судей (оценка да/alt/нет),
    свёртка (Sum/Norm/Норма) и исход (Callback/Alt/-). Шкала оценок РАЗНАЯ
    (2026: 10/4.x/0 by sum; 2015: 1/2.x/3 vector norm; 2022: рус. «1 = след.тур…»)
    — читается из легенды каждого PDF, не хардкодится.
    ФИНАЛЫ («… Finals»): строка = пара (# биб-номер, Имя = лидер\\nфолловер),
    колонки судей (место пары), танц-колонки 1-1..1-K, «Результ.» (итоговое
    место), «Отметки» (место + баллы тай-брейка «7 (19)»); доп. страница может
    быть приложением тай-брейков (судьи + «Результ.» без танц-колонок).

    У отборов JnJ две секции — «Партнеры»/«Leaders» и «Партнерши»/«Followers»
    (итерация 16): у каждой таблицы есть поле section, у main-строк — role
    (LEADER/FOLLOWER/COUPLE/UNKNOWN); секция переносится между страницами,
    пока на странице не найден новый заголовок.

Только pdfplumber extract_tables(): plain-text extraction читает таблицу
«боком» (грабля dance-reports/AGENTS.md).
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from pathlib import Path

import pdfplumber

from src import constants

ROUNDCORES_DIR = constants.RAW_DIR / constants.ENDPOINT_ROUNDSCORES

DANCE_COL_RE = re.compile(r"^\d+\s*-\s*\d+$")
# Коды судей: от «OM» до «BTbs»/«SOvs» (4 символа, смешанный регистр —
# Swing & Snow 2016) и строчные «зр»/«зр1» (зрительское голосование,
# Shooba Dooba 2023) — аудит 2026-12-28. Служебные колонки (Name/Имя/Sum/
# Norm/Result/Результ./Отметки/танц-колонки) отсеиваются раньше.
JUDGE_CODE_RE = re.compile(r"^[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё]{1,3}$")
SUMMARY_COLS = {"sum", "norm", "норма"}
RESULT_COLS = {"результ", "result"}
MARKS_COLS = {"отметки"}
LEGEND_MARKERS = ("score legend", "обозначения", "legend")
JUNK_LINE_RE = re.compile(r"^danceConvention\.net$|^-\s")

VALUE_RE = re.compile(
    r"^\(?\s*(\d+(?:\.\d+)?)\s*\)?\s*(?:\((\d+(?:\.\d+)?)\))?$")
LEGEND_PAIR_RE = re.compile(r"(\d+(?:\.[xXyY]|\.\d+)?)\s*=\s*([^,;]+)")

# Заголовки секций JnJ-отборов (итерация 16): «… - Партнеры» / «… - Партнерши»,
# англ. «… - Prelims - Leaders» / «- Followers»; Pro-Am двузычен
# («Leaders - Prelims - Партнеры») — слова согласованы, конфликт невозможен.
_SECTION_FOLLOWERS_RE = re.compile(r"Партнерши\b|Followers\b", re.IGNORECASE)
_SECTION_LEADERS_RE = re.compile(r"Партнеры\b|Leaders\b", re.IGNORECASE)


def _clean(cell) -> str:
    return re.sub(r"\s+", " ", (cell or "").replace("\n", " ")).strip()


def _norm_header(cell) -> str:
    return _clean(cell).lower().rstrip(".").strip()


def _parse_value(raw: str) -> dict | None:
    """Значение ячейки: «7», «7 (19)», «6 (47)», «(†)», «-» → parts.

    Возвращает {"place": int|None, "points": float|None, "raw": str} или None
    для пустых/прочерков.
    """
    text = (raw or "").strip()
    if not text or text in {"-", "—", "–"}:
        return None
    m = VALUE_RE.match(text)
    if m:
        return {"place": int(m.group(1)) if "." not in m.group(1) else float(m.group(1)),
                "points": float(m.group(2)) if m.group(2) else None,
                "raw": text}
    return {"place": None, "points": None, "raw": text}


def _classify_columns(header: list[str]) -> dict:
    """Колонки шапки → {'judges': [...], 'dances': [...], 'summary': idx|None,
    'result': idx|None, 'marks': idx|None}."""
    columns = {"judges": [], "dances": [], "summary": None, "result": None,
               "marks": None}
    for idx, cell in enumerate(header):
        if idx < 2:
            continue
        norm = _norm_header(cell)
        if DANCE_COL_RE.match(norm.replace(".", "-")):
            columns["dances"].append((idx, _clean(cell)))
        elif norm in SUMMARY_COLS:
            columns["summary"] = idx
        elif norm in RESULT_COLS:
            columns["result"] = idx
        elif norm in MARKS_COLS:
            columns["marks"] = idx
        elif JUDGE_CODE_RE.match(_clean(cell)):
            columns["judges"].append((idx, _clean(cell)))
    return columns


def _parse_legend(text: str) -> dict | None:
    """Легенда отбора → {yes, alt, no, method, raw}; None, если не найдена."""
    for line in text.splitlines():
        low = line.lower()
        if not any(marker in low for marker in LEGEND_MARKERS):
            continue
        pairs = LEGEND_PAIR_RE.findall(line)
        legend = {"raw": line.strip(), "yes": None, "alt": None, "no": None,
                  "method": None}
        for value, label in pairs:
            label_low = label.lower()
            # Порядок важен: «не выходит в след.тур» содержит и «след»/«выходит»
            # (yes-ключи), поэтому NO проверяем первым.
            if (label_low.strip() in ("no", "нет")
                    or "не выходит" in label_low):
                legend["no"] = value
            elif any(k in label_low for k in ("alt", "альт", "может")):
                legend["alt"] = value
            elif any(k in label_low for k in ("yes", "да", "след", "выходит")):
                legend["yes"] = value
        if any(k in low for k in ("sum", "сумм")):
            legend["method"] = "sum"
        elif any(k in low for k in ("norm", "вектор", "норм")):
            legend["method"] = "norm"
        if legend["yes"] and legend["no"]:
            return legend
    return None


def _detect_kind(text: str) -> str:
    """Тип по заголовку страницы: prelim | semi | final | unknown.

    Варианты заголовков (аудит 2026-12-28): Prelims/Prelim/Premils/«Preliims»
    (опечатка)/Отбор(очный); Semis/«Sem Final»/«Sem. Final»/Semi-finals/
    «1/2 финала»/«1/4»/«Полуфинал»; Finals/Final/Финал. Тип может быть
    перенесён на ВТОРУЮ строку («… — Leaders -\nPrelims - Leaders»).
    Ищем только в первых двух непустых строках: в строках судей встречается
    имя «Semion» (ловушка «semi», аудит 2026-12-28).
    """
    lines = [l.strip() for l in text.splitlines() if l.strip()][:2]
    head = "\n".join(lines).lower()
    if re.search(r"preli+m|premi[lm]|отбор", head):
        return "prelim"
    if re.search(r"\bsem\b|semi|полуфинал|1/[248]|четверть", head):
        return "semi"
    if "final" in head or "финал" in head:
        return "final"
    return "unknown"


def _judge_names(text: str, codes: list[str]) -> dict[str, str]:
    """Имена судей из строк «CODE Имя Фамилия» (только коды из шапки)."""
    names: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2 and parts[0] in codes and parts[0] not in names:
            names[parts[0]] = parts[1].strip()
    return names


def _event_name(lines: list[str], judge_codes: set[str]) -> str:
    """Название события: первая содержательная строка после заголовка."""
    for line in lines:
        stripped = line.strip()
        if not stripped or JUNK_LINE_RE.match(stripped):
            continue
        low = stripped.lower()
        if any(marker in low for marker in LEGEND_MARKERS):
            continue
        first_word = stripped.split(None, 1)[0]
        if first_word in judge_codes:
            continue
        if len(stripped.split(None, 1)) == 1 and JUDGE_CODE_RE.match(stripped):
            continue
        return stripped
    return ""


def _split_name(raw: str) -> tuple[str, str]:
    """«лидер\\nфолловер» → (leader, follower); строк может не быть."""
    parts = [p.strip() for p in (raw or "").split("\n") if p.strip()]
    leader = parts[0] if parts else ""
    follower = parts[1] if len(parts) > 1 else ""
    return leader, follower


def _parse_table(table: list[list], columns: dict, kind: str) -> list[dict]:
    """Строки одной таблицы → список записей (шапка и повторы шапки отбрасываются)."""
    rows: list[dict] = []
    for raw_row in table:
        if not raw_row or _clean(raw_row[0]) == "#":
            continue
        cells = [_clean(c) for c in raw_row]
        if len(cells) < len(columns["judges"]) + 2:
            continue
        bib = cells[0]
        name_raw = raw_row[1] or ""
        leader, follower = _split_name(name_raw)
        record: dict = {"bib": bib, "name_raw": _clean(name_raw),
                        "leader": leader, "follower": follower}
        for idx, code in columns["judges"]:
            record.setdefault("scores", {})[code] = _parse_value(
                cells[idx] if idx < len(cells) else "")
        if columns["dances"]:
            record["dances"] = {
                name: _parse_value(cells[idx] if idx < len(cells) else "")
                for idx, name in columns["dances"]}
        if columns["summary"] is not None:
            idx = columns["summary"]
            record["summary"] = _parse_value(cells[idx] if idx < len(cells) else "")
        if columns["result"] is not None:
            idx = columns["result"]
            record["result"] = _parse_value(cells[idx] if idx < len(cells) else "")
        if columns["marks"] is not None:
            idx = columns["marks"]
            record["marks"] = _parse_value(cells[idx] if idx < len(cells) else "")
        rows.append(record)
    return rows


def _page_section(text: str) -> str | None:
    """Секция страницы JnJ-отбора: Партнеры/Leaders → leaders,
    Партнерши/Followers → followers; иначе None (пара/Strictly/финал)."""
    if _SECTION_FOLLOWERS_RE.search(text):
        return "followers"
    if _SECTION_LEADERS_RE.search(text):
        return "leaders"
    return None


def _row_role(row: dict, section: str | None) -> str:
    """Роль строки: COUPLE (пара), LEADER/FOLLOWER (одиночное имя в секции
    JnJ-отбора), UNKNOWN (одиночное имя без секции — в аудит)."""
    leader = (row.get("leader") or "").strip()
    follower = (row.get("follower") or "").strip()
    if leader and follower:
        return "COUPLE"
    if section == "leaders":
        return "LEADER"
    if section == "followers":
        return "FOLLOWER"
    return "UNKNOWN"


def parse_round(round_id: str, path: Path | None = None) -> dict:
    """Разбор одного PDF раунда → словарь (структура в докстринге модуля)."""
    path = path or (ROUNDCORES_DIR / f"{round_id}.pdf")
    if not path.exists():
        raise FileNotFoundError(f"нет PDF раунда {round_id}: {path}")

    with pdfplumber.open(path) as pdf:
        pages_text = [(page.extract_text() or "") for page in pdf.pages]
        tables = []
        section = None
        for page, text in zip(pdf.pages, pages_text):
            sec = _page_section(text)
            if sec:
                section = sec
            for table in page.extract_tables():
                tables.append((section, table))

    kind = _detect_kind(pages_text[0])
    title = next((l.strip() for l in pages_text[0].splitlines() if l.strip()), "")

    parsed_tables = []
    for section, table in tables:
        if not table:
            continue
        columns = _classify_columns(table[0])
        # Главная таблица: танц-колонки (финалы) либо судьи + свёртка/исход
        # (отборы/полуфиналы — у части шаблонов колонки Sum/Norm нет вовсе).
        is_main = bool(columns["dances"]) or (
            kind in ("prelim", "semi") and columns["judges"]
            and (columns["summary"] is not None or columns["result"] is not None))
        table_kind = "main" if is_main else "tiebreak"
        parsed = _parse_table(table, columns, kind)
        if table_kind == "main":
            for row in parsed:
                row["role"] = _row_role(row, section)
        # У секций JnJ-отборов СВОИ панели судей (лидеры: ZV/ДА/OM,
        # партнёрсы: BB/IG/СМ — Westie Fest 2017): коды храним по таблице.
        parsed_tables.append({"kind": table_kind, "section": section,
                              "judge_codes": ([code for _, code in columns["judges"]]
                                              if table_kind == "main" else []),
                              "rows": parsed})

    judge_codes: list[str] = []
    for pt in parsed_tables:
        for code in pt["judge_codes"]:
            if code not in judge_codes:
                judge_codes.append(code)
    # Имена судей — со ВСЕХ страниц: легенды секций могут быть на разных
    # страницах (графля 2026-12-29: имена панели партнёрши на стр. 2).
    names = _judge_names("\n".join(pages_text), set(judge_codes))
    judges = [{"code": code, "name": names.get(code, "")} for code in judge_codes]

    event = ""
    if kind != "unknown":
        event = _event_name(pages_text[0].splitlines()[1:], set(judge_codes))

    result = {
        "round_id": str(round_id),
        "path": str(path),
        "pages": len(pages_text),
        "kind": kind,
        "title": title,
        "event": event,
        "legend": _parse_legend(pages_text[0]) if kind != "final" else None,
        "judges": judges,
        "tables": parsed_tables,
    }
    return result


def iter_round_ids() -> list[str]:
    return sorted(p.stem for p in ROUNDCORES_DIR.glob("*.pdf"))


def audit(limit: int | None = None, seed: int = 20261228) -> dict:
    """Аудит кэша PDF: типы, легенды, аномалии (для критерия итерации 14)."""
    round_ids = iter_round_ids()
    if limit is not None and limit < len(round_ids):
        round_ids = random.Random(seed).sample(round_ids, limit)
    stats = {"total": 0, "prelim": 0, "semi": 0, "final": 0, "unknown_kind": 0,
             "no_legend": 0, "empty": 0, "no_result_col": 0, "errors": []}
    legends: dict[str, int] = {}
    for rid in round_ids:
        stats["total"] += 1
        try:
            parsed = parse_round(rid)
        except Exception as exc:  # noqa: BLE001 — аудит не должен падать
            stats["errors"].append({"round_id": rid, "error": str(exc)})
            continue
        stats[parsed["kind"]] = stats.get(parsed["kind"], 0) + 1
        if parsed["kind"] == "unknown":
            stats["unknown_kind"] += 1
            stats["errors"].append({"round_id": rid,
                                    "error": f"неизвестный тип: {parsed['title'][:60]!r}"})
            continue
        if parsed["kind"] in ("prelim", "semi") and parsed["legend"] is None:
            stats["no_legend"] += 1
            stats["errors"].append({"round_id": rid, "error": "отбор без легенды"})
        if parsed["kind"] in ("prelim", "semi") and parsed["legend"]:
            key = (f"{parsed['legend']['yes']}/{parsed['legend']['alt']}/"
                   f"{parsed['legend']['no']}/{parsed['legend']['method']}")
            legends[key] = legends.get(key, 0) + 1
        main = [t for t in parsed["tables"] if t["kind"] == "main"]
        if not main or not main[0]["rows"]:
            stats["empty"] += 1
            stats["errors"].append({"round_id": rid, "error": "пустая главная таблица"})
    return {"stats": stats, "legends": legends}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Парсинг PDF раундов danceconvention.net (итерация 14)")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--round", help="roundId PDF в data/raw/roundscores/")
    group.add_argument("--audit", action="store_true",
                       help="аудит кэша: типы, легенды, аномалии")
    parser.add_argument("--limit", type=int, default=None,
                        help="для --audit: случайная выборка N PDF (default — все)")
    parser.add_argument("--out", help="путь для сохранения JSON (--round)")
    args = parser.parse_args()

    if args.audit:
        report = audit(limit=args.limit)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    try:
        parsed = parse_round(args.round)
    except (FileNotFoundError, OSError) as exc:
        print(f"ОШИБКА: {exc}", file=sys.stderr)
        return 1
    text = json.dumps(parsed, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"Сохранено: {args.out}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())