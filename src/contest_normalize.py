"""Нормализация названий конкурсов (итерация 9 PLAN.md).

Запуск самостоятельно:
    python -m src.contest_normalize            # отчёт (по умолчанию, ничего не пишет)
    python -m src.contest_normalize --review   # записать data/needs_review_contests.csv
    python -m src.contest_normalize --map      # записать data/processed/contest_map.csv
                                               # (с учётом decision=same из review)

Сетевых запросов нет. Источник: data/processed/participants_*.csv (contest_name).

Цель: JnJ / Jack'n'Jill / Jack and Jill / J&J / Jack-N-Jill — одно и то же;
уровни (Novice/Intermediate/Advanced/All Star/…) остаются РАЗНЫМИ категориями.

Пайплайн канонизации (детерминированный, constants):
  1. html.unescape; типографские кавычки → '.
  2. Из […] удаляются только аннотации раунда ([Finals] — CONTEST_BRACKET_NOISE);
     [F]/[L] у Strictly — значимые дивизионы (аудит: сосуществуют на событии).
  3. Из круглых скобок (…) выбрасываются не-ASCII токены («(뉴커머 잭앤질)»),
     из смешанных («Novice노비스») сохраняется ASCII-часть.
  4. Притяжательное 's → s («Master's» → «Masters»).
  5. JnJ-варианты (regex по цитатам/тире/пробелам) → токен «jnj»;
     «all star(s)» (любая пунктуация) → токен «allstar».
  6. lower, ё→е, Вся пунктуация → пробелы; токены-мусор удалены
     (CONTEST_DROP_TOKENS: and/n/for/division/final(s)/wsdc/0);
     алиасы (advance→advanced, int→intermediate, newcomer→novice, …);
     условный «as»→allstar только при наличии «adv» («Adv/AS»).
  7. Ключ кластера — отсортированное множество токенов (порядок слов
     не важен: «Jack & Jill - Advanced» == «Advanced Jack & Jill»).

Отображаемое имя кластера = contest_display() от сырого имени-представителя
(наибольшее число placements; тай-брейк — больше событий, лексикографически):
порядок слов сохраняется, «jnj» → «Jack & Jill».

Review-пары (шаг 2): display-имена разных кластеров с нечётким сходством ≥
CONTEST_REVIEW_FLOOR плюс ручные подсказки (constants.CONTEST_REVIEW_MANUAL_HINTS).
Рекомендация: «different», если различие — только уровень/стиль (wcs, zouk),
иначе «?». Автоматически ничего НЕ объединяется (AGENTS.md, правило 5);
решения человека — колонка decision в data/needs_review_contests.csv
(сохраняется при перегенерации; ключ — отсортированная пара ключей кластеров).
"""
from __future__ import annotations

import argparse
import csv
import difflib
import glob
import html
import re
import sys
from collections import defaultdict

from src import constants

REVIEW_CSV = constants.DATA_DIR / "needs_review_contests.csv"
MAP_CSV = constants.PROCESSED_DIR / "contest_map.csv"

REVIEW_COLUMNS = ["key_a", "contest_a", "raw_a", "events_a",
                  "key_b", "contest_b", "raw_b", "events_b",
                  "reason", "ratio", "recommendation", "decision"]

_QUOTE_MAP = (("“", '"'), ("”", '"'), ("„", '"'), ("‟", '"'),
              ("‘", "'"), ("’", "'"), ("‛", "'"))

# JnJ-семейство: jack/j + связка (and/n/&) + jill/j, разделители — цитаты,
# тире, пробелы. «JackPot'n'Jill» НЕ матчится (между jack и n есть «pot»).
_JNJ_PATTERNS = (
    re.compile(r"jack['\"`\-\s]*and['\"`\-\s]*jill", re.IGNORECASE),
    re.compile(r"jack['\"`\-\s]*&['\"`\-\s]*jill", re.IGNORECASE),
    re.compile(r"jack['\"`\-\s]*n['\"`\-\s]*jill", re.IGNORECASE),
    re.compile(r"\bj['\"`\-\s]*n['\"`\-\s]*j\b", re.IGNORECASE),
    re.compile(r"\bj['\"`\-\s]*&['\"`\-\s]*j\b", re.IGNORECASE),
)
_ALLSTAR = re.compile(r"all['\"`\-\s]*stars?\b", re.IGNORECASE)
_BRACKET_SQ = re.compile(r"\[([^\]]*)\]")
_BRACKET_ROUND = re.compile(r"\(([^()]*)\)")
_POSSESSIVE = re.compile(r"(\w)['\u2019]s\b")
_NONWORD = re.compile(r"[^\w\s]", re.UNICODE)

# Токены, различие которыми автоматически считается «разные категории»
# (уровни и стили танца) — рекомендация different в review-файл.
_SEMANTIC_DIFF_TOKENS = set(constants.CONTEST_LEVEL_ORDER) | {"wcs", "zouk"}


def _contest_tokens(raw: str) -> tuple[list[str], set[str]]:
    """Сырое имя → токены в порядке появления + флаги очистки."""
    flags: set[str] = set()
    s = html.unescape(raw or "")
    for a, b in _QUOTE_MAP:
        s = s.replace(a, b)

    def _clean_sq(m: re.Match) -> str:
        # […]: удаляем только аннотации раунда ([Finals]); [F]/[L] — значимые
        # дивизионы (сосуществуют на одном событии), остаются токенами.
        content = re.sub(r"[^\w]", "", m.group(1).lower())
        if content in constants.CONTEST_BRACKET_NOISE:
            flags.add("brackets_stripped")
            return " "
        return " " + m.group(1) + " "

    s = _BRACKET_SQ.sub(_clean_sq, s)

    def _clean_round(m: re.Match) -> str:
        # (…): не-ASCII токены выбрасываем («(뉴커머 잭앤질)»), но из смешанных
        # токенов («Novice노비스») сохраняем ASCII-часть — уровни важны.
        kept: list[str] = []
        for w in m.group(1).split():
            if w.isascii():
                kept.append(w)
            else:
                kept.extend(re.findall(r"[A-Za-z]{2,}", w))
        if len(kept) < len(m.group(1).split()):
            flags.add("nonlatin_stripped")
        return " " + " ".join(kept) + " "

    s = _BRACKET_ROUND.sub(_clean_round, s)
    s = _POSSESSIVE.sub(r"\1", s)
    for pat in _JNJ_PATTERNS:
        s = pat.sub(" jnj ", s)
    s = _ALLSTAR.sub(" allstar ", s)
    s = s.lower().replace("ё", "е")
    s = _NONWORD.sub(" ", s)
    return s.split(), flags


def _apply_aliases(tokens: list[str]) -> list[str]:
    """Удаление мусорных токенов и применение алиасов (константы).

    Два прохода: сначала безусловные алиасы (adv→advanced), затем условные
    («as»→allstar только когда в результате есть «advanced» — «Adv/AS»).
    """
    out: list[str] = []
    for t in tokens:
        if t in constants.CONTEST_DROP_TOKENS:
            continue
        out.extend(constants.CONTEST_TOKEN_ALIASES.get(t, t).split())
    if any(t in constants.CONTEST_CONDITIONAL_ALIASES for t in out):
        second = []
        for t in out:
            cond = constants.CONTEST_CONDITIONAL_ALIASES.get(t)
            if cond and cond[0] in out:
                t = cond[1]
            second.append(t)
        out = second
    return out


def contest_key(raw: str) -> str:
    """Канонический ключ: отсортированное множество нормализованных токенов."""
    tokens, _ = _contest_tokens(raw)
    return " ".join(sorted(set(_apply_aliases(tokens))))


def contest_display(raw: str) -> str:
    """Читаемое имя: порядок слов исходника, jnj → «Jack & Jill»."""
    tokens, _ = _contest_tokens(raw)
    seen: set[str] = set()
    parts: list[str] = []
    for t in _apply_aliases(tokens):
        if t in seen:
            continue
        seen.add(t)
        if t == "jnj":
            parts.append(constants.CONTEST_JNJ_DISPLAY)
        elif t == "allstar":
            parts.append("All Star")
        elif t in constants.CONTEST_DISPLAY_OVERRIDES:
            parts.append(constants.CONTEST_DISPLAY_OVERRIDES[t])
        else:
            parts.append(t.capitalize())
    return " ".join(parts)


def load_names() -> dict[str, dict]:
    """Сырое contest_name → {events: set(event_id), placements: int}."""
    stats: dict[str, dict] = defaultdict(lambda: {"events": set(), "placements": 0})
    paths = sorted(glob.glob(str(constants.PROCESSED_DIR / "participants_*.csv")))
    if not paths:
        print("ОШИБКА: нет data/processed/participants_*.csv — "
              "сначала выполните python -m src.run_all", file=sys.stderr)
        sys.exit(1)
    for path in paths:
        event_id = path.rsplit("participants_", 1)[1].removesuffix(".csv")
        with open(path, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                name = row.get("contest_name") or ""
                if not name.strip():
                    continue
                stats[name]["events"].add(event_id)
                stats[name]["placements"] += 1
    return stats


def representative(raws: list[str], stats: dict[str, dict]) -> str:
    """Сырое имя-представитель кластера (для display)."""
    return min(raws, key=lambda r: (-stats[r]["placements"], -len(stats[r]["events"]), r))


def build_clusters(stats: dict[str, dict]) -> dict[str, list[str]]:
    clusters: dict[str, list[str]] = defaultdict(list)
    for raw in stats:
        clusters[contest_key(raw)].append(raw)
    return clusters


def _loose(display: str) -> str:
    return re.sub(r"[^a-zа-яё0-9]+", "", display.lower())


def _recommendation(ka: str, kb: str) -> str:
    manual = constants.CONTEST_REVIEW_RECOMMENDATIONS.get(tuple(sorted((ka, kb))))
    if manual:
        return manual
    diff = set(ka.split()) ^ set(kb.split())
    # Различие — только уровни/стили танца или возрастные цифры (35+, 50+) —
    # это заведомо разные категории.
    if diff and (diff <= _SEMANTIC_DIFF_TOKENS
                 or any(t.isdigit() for t in diff)):
        return "different"
    return "?"


def build_review_pairs(clusters: dict[str, list[str]], stats: dict[str, dict]):
    """Review-кандидаты: fuzzy display-имён + ручные подсказки."""
    keys = sorted(clusters)
    display = {k: contest_display(representative(clusters[k], stats)) for k in keys}
    pairs: dict[tuple[str, str], dict] = {}

    for i, ka in enumerate(keys):
        for kb in keys[i + 1:]:
            # Обзор ограничиваем JnJ-семейством: прочие конкурсы (Strictly,
            # ProAm, SHOW…) не цель итерации 9, их fuzzy-шум только мешает.
            if not (is_jnj(ka) or is_jnj(kb)):
                continue
            ratio = difflib.SequenceMatcher(None, _loose(display[ka]),
                                           _loose(display[kb])).ratio()
            if ratio < constants.CONTEST_REVIEW_FLOOR:
                continue
            key = tuple(sorted((ka, kb)))
            pairs[key] = {"key_a": key[0], "key_b": key[1], "reason": "fuzzy",
                          "ratio": round(ratio, 3),
                          "recommendation": _recommendation(ka, kb)}

    for ka, kb in sorted(constants.CONTEST_REVIEW_MANUAL_HINTS):
        if ka not in clusters or kb not in clusters:
            print(f"ПРЕДУПРЕЖДЕНИЕ: ручная подсказка — ключа нет в данных: "
                  f"{ka!r} / {kb!r}", file=sys.stderr)
            continue
        key = tuple(sorted((ka, kb)))
        if key in pairs:
            continue
        ratio = difflib.SequenceMatcher(None, _loose(display[ka]),
                                        _loose(display[kb])).ratio()
        pairs[key] = {"key_a": key[0], "key_b": key[1], "reason": "manual_hint",
                      "ratio": round(ratio, 3),
                      "recommendation": _recommendation(ka, kb)}

    rows = []
    for key in sorted(pairs):
        p = pairs[key]
        ka, kb = p["key_a"], p["key_b"]
        rows.append({
            "key_a": ka,
            "contest_a": display[ka],
            "raw_a": representative(clusters[ka], stats),
            "events_a": len({e for r in clusters[ka] for e in stats[r]["events"]}),
            "key_b": kb,
            "contest_b": display[kb],
            "raw_b": representative(clusters[kb], stats),
            "events_b": len({e for r in clusters[kb] for e in stats[r]["events"]}),
            "reason": p["reason"], "ratio": f"{p['ratio']:.3f}",
            "recommendation": p["recommendation"], "decision": "",
        })
    return rows


def load_old_decisions() -> dict[tuple[str, str], str]:
    old: dict[tuple[str, str], str] = {}
    if not REVIEW_CSV.exists():
        return old
    with open(REVIEW_CSV, encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            key = tuple(sorted((row.get("key_a", ""), row.get("key_b", ""))))
            decision = (row.get("decision") or "").strip().lower()
            if decision in ("same", "different"):
                old[key] = decision
    return old


class _UnionFind:
    """Объединение кластеров по решениям decision=same (как в event_groups)."""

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


def build_canonical_map(stats: dict[str, dict]) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """Сырое имя → каноническое отображаемое имя.

    Кластеры decision=same склеиваются (union-find); канон кластера —
    contest_display() от представителя объединённой группы (наибольшее число
    placements). Возвращает (raw_to_canonical, склеенные пары).
    """
    clusters = build_clusters(stats)
    decisions = load_old_decisions()
    uf = _UnionFind()
    for key in clusters:
        uf.find(key)
    merged: list[tuple[str, str]] = []
    for key, decision in sorted(decisions.items()):
        if decision != "same":
            continue
        ka, kb = key
        if ka not in clusters or kb not in clusters:
            print(f"ПРЕДУПРЕЖДЕНИЕ: решение same для кластеров, которых нет в данных: "
                  f"{ka!r} / {kb!r} — пропущено", file=sys.stderr)
            continue
        if uf.union(ka, kb):
            merged.append((ka, kb))
    groups: dict[str, list[str]] = defaultdict(list)
    for key in clusters:
        groups[uf.find(key)].append(key)
    canon_by_key: dict[str, str] = {}
    for keys in groups.values():
        raws = [r for k in keys for r in clusters[k]]
        canon = contest_display(representative(raws, stats))
        for key in keys:
            canon_by_key[key] = canon
    raw_to_canon = {raw: canon_by_key[contest_key(raw)] for raw in stats}
    for raw, canon in list(raw_to_canon.items()):
        target = constants.CONTEST_BARE_LEVEL_TO_JNJ.get(contest_key(raw))
        if not target:
            continue
        if target not in canon_by_key:
            print(f"ПРЕДУПРЕЖДЕНИЕ: голый уровень {contest_key(raw)!r} → JnJ-кластер "
                  f"{target!r} отсутствует в данных — имя оставлено как есть",
                  file=sys.stderr)
            continue
        raw_to_canon[raw] = canon_by_key[target]
    return raw_to_canon, merged


MAP_COLUMNS = ["raw_contest_name", "contest_key", "contest_canonical",
               "events_count", "placements_count"]


def write_map_csv(raw_to_canon: dict[str, str], stats: dict[str, dict]) -> None:
    MAP_CSV.parent.mkdir(parents=True, exist_ok=True)
    with open(MAP_CSV, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=MAP_COLUMNS)
        writer.writeheader()
        for raw in sorted(raw_to_canon):
            writer.writerow({
                "raw_contest_name": raw,
                "contest_key": contest_key(raw),
                "contest_canonical": raw_to_canon[raw],
                "events_count": len(stats[raw]["events"]),
                "placements_count": stats[raw]["placements"],
            })


def load_contest_map() -> dict[str, str]:
    """Сырое имя → канон из contest_map.csv (пусто, если файла нет)."""
    if not MAP_CSV.exists():
        return {}
    with open(MAP_CSV, encoding="utf-8", newline="") as fh:
        return {row["raw_contest_name"]: row["contest_canonical"]
                for row in csv.DictReader(fh)}


def canonical_for(raw: str) -> str:
    """Каноническое имя для сырого: contest_map.csv → голый уровень через JnJ → детерминированно.

    Голые уровни («Novice», «Intermediate», …) в карте уже разрешены (python -m
    src.contest_normalize --map); ветка с JnJ-ключом — запасной путь, если карта
    ещё не перегенерирована.
    """
    contest_map = load_contest_map()
    mapped = contest_map.get(raw)
    if mapped:
        return mapped
    target = constants.CONTEST_BARE_LEVEL_TO_JNJ.get(contest_key(raw))
    if target:
        for raw_name, canonical in contest_map.items():
            if contest_key(raw_name) == target:
                return canonical
    return contest_display(raw)


def write_review_csv(rows: list[dict], old_decisions) -> None:
    REVIEW_CSV.parent.mkdir(parents=True, exist_ok=True)
    with open(REVIEW_CSV, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=REVIEW_COLUMNS)
        writer.writeheader()
        for row in rows:
            key = tuple(sorted((row["key_a"], row["key_b"])))
            row["decision"] = old_decisions.get(key, "")
            writer.writerow(row)


def is_jnj(key: str) -> bool:
    return "jnj" in key.split()


def print_report(stats, clusters, review_rows) -> None:
    jnj_raws = [r for r in stats if is_jnj(contest_key(r))]
    jnj_clusters = {k: v for k, v in clusters.items() if is_jnj(k)}
    nonjnj_raws = [r for r in stats if not is_jnj(contest_key(r))]
    nonjnj_clusters = {k: v for k, v in clusters.items() if not is_jnj(k)}
    empty = [k for k in clusters if not k]
    if empty:
        print("ПРЕДУПРЕЖДЕНИЕ: есть сырые имена с пустым ключом (все токены удалены):",
              [r for r in stats if not contest_key(r)])

    print(f"Сырых имён: {len(stats)} | канонических ключей: {len(clusters)} "
          f"(схлопнуто: {len(stats) - len(clusters)})")
    print(f"JnJ-семейство: {len(jnj_raws)} сырых имён → {len(jnj_clusters)} категорий "
          f"| прочее: {len(nonjnj_raws)} → {len(nonjnj_clusters)}")

    print("\n=== Крупнейшие JnJ-кластеры (сырые варианты) ===")
    big = sorted(jnj_clusters.items(),
                 key=lambda kv: -sum(stats[r]["placements"] for r in kv[1]))
    for key, raws in big[:15]:
        placements = sum(stats[r]["placements"] for r in raws)
        events = len({e for r in raws for e in stats[r]["events"]})
        print(f"  {key!r}: {len(raws)} имён, {placements} placements, {events} событий")
        for r in sorted(raws, key=lambda r: -stats[r]["placements"])[:6]:
            print(f"      {stats[r]['placements']:6d}  {r!r}")
        if len(raws) > 6:
            print(f"      … ещё {len(raws) - 6}")

    print(f"\n=== Review-пары ({len(review_rows)}) — decision заполняет человек ===")
    for r in review_rows:
        print(f"  {r['ratio']} | {r['contest_a']!r} ↔ {r['contest_b']!r}")
        print(f"        reason={r['reason']} | rec={r['recommendation']} "
              f"| {r['events_a']} vs {r['events_b']} событ.")

    flagged = []
    for raw in stats:
        flags = {f for f in _contest_tokens(raw)[1] if f.endswith("_stripped")}
        if flags:
            flagged.append((raw, "+".join(sorted(flags))))
    if flagged:
        print("\n=== Имена с очисткой скобок/нелатыни (для сведения) ===")
        for raw, flag in sorted(flagged):
            print(f"  [{flag}] {raw!r} → {contest_display(raw)!r}")

    print_bare_levels(stats, clusters)


BARE_LEVELS = ("novice", "intermediate", "sophisticated", "advanced", "allstar")


def print_bare_levels(stats, clusters) -> None:
    """Голые уровни: где встречаются и в какой JnJ-кластер схлопнуты (constants)."""
    print("\n=== Голые уровни (решение — в constants.CONTEST_BARE_LEVEL_TO_JNJ) ===")
    for level in BARE_LEVELS:
        raws = [r for r in stats if contest_key(r) == level]
        if not raws:
            continue
        placements = sum(stats[r]["placements"] for r in raws)
        events = sorted({e for r in raws for e in stats[r]["events"]})
        target = constants.CONTEST_BARE_LEVEL_TO_JNJ.get(level)
        if target:
            raws_jnj = [r for r in stats if contest_key(r) == target]
            if raws_jnj:
                canon = contest_display(representative(raws_jnj, stats))
                status = f"→ JnJ {target!r} ({canon!r})"
            else:
                status = f"→ JnJ {target!r} — КЛАСТЕРА НЕТ В ДАННЫХ"
        else:
            status = "ЖДЁТ РЕШЕНИЯ"
        print(f"  {level!r}: {len(raws)} сырых имён, {placements} placements, "
              f"{len(events)} событий — {status}")
        for r in sorted(raws, key=lambda r: -stats[r]["placements"]):
            print(f"      {stats[r]['placements']:6d}  {r!r}  ({len(stats[r]['events'])} событ.)")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Нормализация названий конкурсов (отчёт / review-файл / карта)")
    parser.add_argument("--review", action="store_true",
                        help="записать data/needs_review_contests.csv (решения сохраняются)")
    parser.add_argument("--map", action="store_true",
                        help="записать data/processed/contest_map.csv "
                             "(с учётом decision=same из review-файла)")
    args = parser.parse_args()

    stats = load_names()
    clusters = build_clusters(stats)
    review_rows = build_review_pairs(clusters, stats)

    if args.review:
        old = load_old_decisions()
        write_review_csv(review_rows, old)
        decided = sum(1 for r in review_rows if r["decision"])
        print(f"Сохранено: {REVIEW_CSV} ({len(review_rows)} пар, "
              f"сохранённых решений same/different: {decided})")
    if args.map:
        raw_to_canon, merged = build_canonical_map(stats)
        write_map_csv(raw_to_canon, stats)
        categories = len(set(raw_to_canon.values()))
        print(f"Сохранено: {MAP_CSV} ({len(raw_to_canon)} имён → {categories} категорий, "
              f"применённых склеек decision=same: {len(merged)})")
        for ka, kb in merged:
            print(f"  склеено: {ka!r} + {kb!r}")
    if not (args.review or args.map):
        print("Режим отчёта: файлы не записаны. Запись: --review, --map")

    print_report(stats, clusters, review_rows)
    return 0


if __name__ == "__main__":
    sys.exit(main())
