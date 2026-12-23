"""Загрузка данных и общие фильтры (VIZ_SPEC.md): «только Россия», селектор года.

Приложение только ЧИТАЕТ данные: events.csv и participants_*.csv здесь никогда
не изменяются. Единственный загруженный DataFrame мероприятий используют все
экраны — расхождения подсчётов между экранами исключены. Здесь же — ЕДИНАЯ
функция подсчёта уникальных участников события (event_persons), её используют
все экраны (правило VIZ_SPEC.md).
"""
from __future__ import annotations

import csv
import difflib
import glob
import html
import re
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd
import streamlit as st

from src import constants
from src.dedupe import canonicalize
from src.report import build_person_resolver

EVENTS_CSV = constants.PROCESSED_DIR / "events.csv"
RUSSIA = "RU"
_TEXT_COLUMNS = ("start_date", "end_date", "location", "country")


@st.cache_data
def _events_cached(path: str, mtime: float) -> pd.DataFrame:
    """Внутренний кэш events.csv; ключ — путь + mtime (VIZ_SPEC, V-итерация 4)."""
    df = pd.read_csv(path, dtype={"event_id": str, "year": "int64"})
    for col in _TEXT_COLUMNS:
        if col in df.columns:
            df[col] = df[col].fillna("").astype(str)
    return df


def load_events() -> pd.DataFrame:
    """events.csv → DataFrame; event_id — str, year — int64, пустые тексты → ''.

    Кэш по ключу «путь + mtime»: ручная правка файла инвалидирует кэш.
    """
    if not EVENTS_CSV.exists():
        st.error(f"Нет {EVENTS_CSV} — сначала выполните: python -m src.fetch_events "
                 "и python -m src.enrich_events --write")
        st.stop()
    return _events_cached(str(EVENTS_CSV), EVENTS_CSV.stat().st_mtime)


def date_range(start: str, end: str) -> str:
    """Человекочитаемая дата: '2018-01-05' или '2018-01-05 — 2018-01-07'."""
    start = (start or "").strip()
    end = (end or "").strip()
    if not start:
        return "—"
    if not end or end == start:
        return start
    return f"{start} — {end}"


def push_nav() -> None:
    """Класть в стек навигации снимок ТЕКУЩЕГО экрана и его контекста (V-итерация 4).

    Вызывается экранами перед переходом по клику и из viz.app.goto. Снимок
    контекста нужен, потому что selected_event/selected_participant — общие
    слоты, их затирает следующий переход, а «Назад» должен восстановить
    именно тот экран и тот контекст, к которым вёл стек.
    Контекст снимается только у экранов, которые его используют:
    event → selected_event, participant → selected_participant.

    Функция живёт здесь, а не в viz/app.py: app.py исполняется streamlit'ом
    как __main__, и его импорт из экранов привёл бы к повторному запуску
    main() и дублю виджета key="screen" (проверено — StreamlitDuplicateElementKey).
    """
    screen = st.session_state.get("screen", "by_year")
    entry: dict = {"screen": screen}
    if screen == "event":
        entry["event"] = st.session_state.get("selected_event")
    elif screen == "participant":
        entry["participant"] = st.session_state.get("selected_participant")
    st.session_state.setdefault("nav_stack", []).append(entry)


def event_dict(row) -> dict:
    """Строка events.csv (Series) → словарь selected_event для перехода на экран 2.

    Единый формат для всех переходов «год → событие» и «тайлайн → событие».
    """
    return {
        "event_id": str(row["event_id"]),
        "name": html.unescape(str(row["name"])),
        "year": int(row["year"]),
        "url": str(row["url"]),
        "date": date_range(str(row["start_date"]), str(row["end_date"])),
        "start_date": str(row["start_date"]),
        "location": html.unescape(str(row["location"])),
        "country": str(row["country"]),
    }


def filter_events(df: pd.DataFrame, only_russia: bool) -> pd.DataFrame:
    """Фильтр «только Россия» по стране мероприятия (ISO alpha-2 из enrich_events)."""
    if not only_russia:
        return df
    return df[df["country"] == RUSSIA]


def year_selector(df: pd.DataFrame) -> int | None:
    """Selectbox года по отфильтрованным данным; default — последний год.

    Если старый выбор пропал из списка (переключён фильтр России), состояние
    сбрасывается до создания виджета — иначе selectbox упал бы на устаревшем значении.
    """
    years = [int(y) for y in sorted(df["year"].unique())]
    if not years:
        return None
    current = st.session_state.get("year_selector")
    if current is not None and int(current) not in years:
        del st.session_state.year_selector
        current = None
    index = years.index(int(current)) if current is not None else len(years) - 1
    return int(st.selectbox("Год", years, index=index, key="year_selector"))


# ---------- Участники события (экран 2, V-итерация 2) ----------

MASK_MARKER = "*"


def normalize_city(raw: str) -> str:
    """Лёгкая нормализация города (VIZ_SPEC, V-итерация 2).

    Пробелы → «до первой запятой» («Moscow, Moscow» → Moscow) → снятие «г.» →
    CITY_ALIASES (Moscow → Москва). Пусто и маскировка «**» → "" (неизвестно).
    """
    city = re.sub(r"\s+", " ", (raw or "").strip())
    if not city or "*" in city:  # пусто или маскировка («**», «*******») → неизвестно
        return ""
    if "," in city:
        city = city.split(",", 1)[0].strip()
    city = re.sub(r"^г\.\s*", "", city)
    return constants.CITY_ALIASES.get(city.casefold(), city)


@st.cache_resource
def _resolver_cached(name_map_path: str, name_map_mtime: float,
                     review_path: str, review_mtime: float):
    """Внутренний кэш resolver'а; ключ — пути + mtime обоих файлов (V-итерация 4)."""
    with open(name_map_path, encoding="utf-8", newline="") as fh:
        canonical_of = {r["raw_name"]: r["canonical_name"] for r in csv.DictReader(fh)}
    find, _ = build_person_resolver()
    return canonical_of, find


def get_person_resolver():
    """(raw→canonical, find слияний decision=same) — как в src/report.py.

    Единый источник определений личности для всех экранов; кэш
    инвалидируется изменением name_map.csv или needs_review.csv.
    """
    name_map_path = constants.PROCESSED_DIR / "name_map.csv"
    if not name_map_path.exists():
        st.error(f"Нет {name_map_path} — сначала выполните: python -m src.dedupe")
        st.stop()
    review_path = constants.DATA_DIR / "needs_review.csv"
    review_mtime = review_path.stat().st_mtime if review_path.exists() else 0.0
    return _resolver_cached(str(name_map_path), name_map_path.stat().st_mtime,
                            str(review_path), review_mtime)


@st.cache_data
def _participants_cached(path: str, mtime: float) -> pd.DataFrame:
    """Внутренний кэш participants-файла; ключ — путь + mtime (V-итерация 4)."""
    try:
        return pd.read_csv(path, dtype=str, keep_default_na=False)
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def load_participants(event_id: str) -> pd.DataFrame:
    """participants_<event_id>.csv → DataFrame (все значения — str).

    Отсутствующий или пустой файл → пустой DataFrame (событие без результатов).
    """
    path = constants.PROCESSED_DIR / f"participants_{event_id}.csv"
    if not path.exists() or path.stat().st_size == 0:
        return pd.DataFrame()
    return _participants_cached(str(path), path.stat().st_mtime)


def event_persons(df: pd.DataFrame) -> tuple[dict[str, dict], int]:
    """ЕДИНЫЙ подсчёт уникальных участников события (используют все экраны).

    Личность = канон-имя + слияния decision=same (src/report.py); имя берётся
    из ЛЮБОГО поля строки (competitor_name или partner_name — место в паре
    общее, урок итерации 7 PLAN.md); маски «***» исключены из подсчёта.

    Возвращает (persons, masked_rows):
      persons[личность] = {"person": ключ личности,
                           "name": отображаемое имя (само частое написание),
                           "city": нормализованный город ("" — неизвестно),
                           "country": страна ("" — неизвестно/маска),
                           "best_rank": лучшее место (int) или None,
                           "category": конкурс лучшего места,
                           "placements": число заездов с местом}
      masked_rows — число строк с анонимными именами (хотя бы в одном поле).
    """
    if df.empty:
        return {}, 0
    canonical_of, find = get_person_resolver()

    names: dict[str, Counter] = defaultdict(Counter)
    cities: dict[str, Counter] = defaultdict(Counter)
    countries: dict[str, Counter] = defaultdict(Counter)
    best: dict[str, int] = {}
    category_of: dict[str, str] = {}
    placements: Counter = Counter()
    masked_rows = 0

    for _, row in df.iterrows():
        row_masked = False
        for name_f, city_f, country_f in (
                ("competitor_name", "competitor_city", "competitor_country"),
                ("partner_name", "partner_city", "partner_country")):
            name = (row.get(name_f) or "").strip()
            if not name:
                continue
            if MASK_MARKER in name:
                row_masked = True
                continue
            person = find(canonical_of.get(name) or canonicalize(name))
            names[person][name] += 1
            city = normalize_city(row.get(city_f) or "")
            if city:
                cities[person][city] += 1
            country = (row.get(country_f) or "").strip()
            if country and country != MASK_MARKER * 2:
                countries[person][country] += 1
            rank_raw = (row.get("rank") or "").strip()
            if rank_raw.isdigit():
                rank = int(rank_raw)
                placements[person] += 1
                if person not in best or rank < best[person]:
                    best[person] = rank
                    category_of[person] = (row.get("contest_canonical")
                                           or row.get("contest_name") or "")
        if row_masked:
            masked_rows += 1

    persons: dict[str, dict] = {}
    for person, name_counter in names.items():
        persons[person] = {
            "person": person,
            "name": html.unescape(name_counter.most_common(1)[0][0]),
            "city": cities[person].most_common(1)[0][0] if cities[person] else "",
            "country": countries[person].most_common(1)[0][0] if countries[person] else "",
            "best_rank": best.get(person),
            "category": html.unescape(category_of.get(person, "")),
            "placements": placements[person],
        }
    return persons, masked_rows


# ---------- Глобальный индекс участника (экран 3, V-итерация 3) ----------

@st.cache_data
def _mentions_index_cached(file_keys: tuple) -> dict[str, list[dict]]:
    """Внутренний кэш индекса; ключ — кортеж (путь, mtime) всех файлов (V-итерация 4)."""
    canonical_of, find = get_person_resolver()
    index: dict[str, list[dict]] = defaultdict(list)
    for path, _mtime in file_keys:
        event_id = path.rsplit("participants_", 1)[1].removesuffix(".csv")
        with open(path, encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                competitor = (row.get("competitor_name") or "").strip()
                partner = (row.get("partner_name") or "").strip()
                rank_raw = (row.get("rank") or "").strip()
                rank = int(rank_raw) if rank_raw.isdigit() else None
                for side, name, other, city_f, country_f in (
                        ("competitor", competitor, partner,
                         "competitor_city", "competitor_country"),
                        ("partner", partner, competitor,
                         "partner_city", "partner_country")):
                    if not name or MASK_MARKER in name:
                        continue
                    person = find(canonical_of.get(name) or canonicalize(name))
                    index[person].append({
                        "event_id": event_id,
                        "side": side,
                        "name": name,
                        "partner": other if other and MASK_MARKER not in other else "",
                        "contest_name": row.get("contest_name") or "",
                        "contest_canonical": row.get("contest_canonical") or "",
                        "division_type": row.get("division_type") or "",
                        "round_name": row.get("round_name") or "",
                        "is_final": row.get("is_final") == "True",
                        "rank": rank,
                        "city": (row.get(city_f) or "").strip(),
                        "country": (row.get(country_f) or "").strip(),
                    })
    return dict(index)


def load_mentions_index() -> dict[str, list[dict]]:
    """Однократный проход всех participants_*.csv: личность → список упоминаний.

    Упоминание = одна строка файла, где имя личности встречается в
    competitor_name или partner_name (маски «***» пропущены). Поля упоминания:
    event_id, side ("competitor"/"partner"), name (сырое написание),
    partner (сырое имя второй стороны пары, "" если нет/замаскировано),
    contest_name, contest_canonical (итерация 9: каноническое название
    конкурса, JnJ-семейство схлопнуто), division_type, round_name, is_final,
    rank (int или None), city, country (сырые значения как в CSV).
    Кэш — по кортежу (путь, mtime) всех файлов: любое изменение любого
    participants-файла инвалидирует индекс.
    """
    paths = sorted(glob.glob(str(constants.PROCESSED_DIR / "participants_*.csv")))
    file_keys = tuple((p, Path(p).stat().st_mtime) for p in paths)
    return _mentions_index_cached(file_keys)


@st.cache_data
def person_display_names() -> dict[str, dict]:
    """Личность → {"display": имя для показа, "variants": множество сырых написаний}.

    Отображаемое имя — самое частое написание личности во всех данных.
    """
    index = load_mentions_index()
    out: dict[str, dict] = {}
    for person, mentions in index.items():
        counter = Counter(m["name"] for m in mentions)
        out[person] = {
            "display": html.unescape(counter.most_common(1)[0][0]),
            "variants": set(counter),
        }
    return out


@st.cache_data
def _needs_review_cached(review_path: str, mtime: float) -> dict[str, list[dict]]:
    """Внутренний кэш needs_review; ключ — путь + mtime (V-итерация 4)."""
    _, find = get_person_resolver()
    by_person: dict[str, list[dict]] = defaultdict(list)
    with open(review_path, encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            a, b = row["name_a"], row["name_b"]
            item = {"pair": (a, b),
                    "reason": row.get("reason") or "",
                    "decision": (row.get("decision") or "").strip().lower()}
            root_a = find(a)
            by_person[root_a].append(item)
            root_b = find(b)
            if root_b != root_a:
                by_person[root_b].append(dict(item))
    return dict(by_person)


def load_needs_review_by_person() -> dict[str, list[dict]]:
    """Личность → пары из data/needs_review.csv: {"pair": (a, b), "reason", "decision"}.

    Пары decision=same уже слиты в одну личность (intersection по union-find);
    decision=different — явно разные люди; пустой decision — не разобрано.
    """
    review_path = constants.DATA_DIR / "needs_review.csv"
    if not review_path.exists():
        return {}
    return _needs_review_cached(str(review_path), review_path.stat().st_mtime)


FUZZY_THRESHOLD = 0.6


def search_persons(query: str, limit: int = 10) -> list[dict]:
    """Поиск личности по имени: точное совпадение > подстрока > difflib-сходство.

    Возвращает [{"person", "name", "events"}], отсортированный по релевантности;
    events — число мероприятий личности (для различения однофамильцев).
    """
    q = (query or "").strip().casefold()
    if not q:
        return []
    index = load_mentions_index()
    names = person_display_names()
    ranked: list[tuple[int, float, str, str]] = []  # (группа, -оценка, person, display)
    for person, info in names.items():
        display_cf = info["display"].casefold()
        variants_cf = {v.casefold() for v in info["variants"]}
        if display_cf == q or q in variants_cf:
            ranked.append((0, 0.0, person, info["display"]))
        elif q in display_cf or any(q in v for v in variants_cf):
            ranked.append((1, 0.0, person, info["display"]))
        else:
            best_ratio = max(
                [difflib.SequenceMatcher(None, q, display_cf).ratio()]
                + [difflib.SequenceMatcher(None, q, v).ratio() for v in variants_cf])
            if best_ratio >= FUZZY_THRESHOLD:
                ranked.append((2, best_ratio, person, info["display"]))
    ranked.sort(key=lambda t: (t[0], -t[1], t[3]))
    results = []
    for _, _, person, display in ranked[:limit]:
        results.append({
            "person": person,
            "name": display,
            "events": len({m["event_id"] for m in index.get(person, [])}),
        })
    return results


# ---------- История мероприятия (экран «history», V-итерация 5) ----------

EVENT_GROUPS_CSV = constants.PROCESSED_DIR / "event_groups.csv"


@st.cache_data
def _event_groups_cached(path: str, mtime: float) -> list[dict]:
    """Внутренний кэш event_groups.csv; ключ — путь + mtime (как везде)."""
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def load_event_groups() -> dict[str, list[dict]]:
    """group_key → список выпусков серии (словари events.csv, хронологически).

    Источник — data/processed/event_groups.csv (python -m src.event_groups --write).
    """
    if not EVENT_GROUPS_CSV.exists():
        st.error(f"Нет {EVENT_GROUPS_CSV} — сначала выполните: python -m src.event_groups --write")
        st.stop()
    rows = _event_groups_cached(str(EVENT_GROUPS_CSV), EVENT_GROUPS_CSV.stat().st_mtime)
    ev_by_id = {r["event_id"]: event_dict(r) for _, r in load_events().iterrows()}
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        ev = ev_by_id.get(r["event_id"])
        if ev is not None:
            groups[r["group_key"]].append(ev)
    for evs in groups.values():
        evs.sort(key=lambda e: (e["start_date"], e["event_id"]))
    return dict(groups)


def group_display_name(group_key: str, editions: list[dict]) -> str:
    """Отображаемое имя серии: имя последнего выпуска без года."""
    latest = max(editions, key=lambda e: (e["year"], e["start_date"]))
    name = re.sub(r"\b(19|20)\d{2}\b", "", latest["name"])
    name = re.sub(r"'\d{2}", "", name)
    name = re.sub(r"[\s–—\-_:]+$", "", name).strip()
    return name or latest["name"]


def search_event_groups(query: str, limit: int = 10) -> list[dict]:
    """Поиск серии по названию: точное > подстрока > difflib; только серии ≥2 выпусков."""
    q = (query or "").strip().casefold()
    if not q:
        return []
    groups = load_event_groups()
    results = []
    for gk, editions in groups.items():
        if len(editions) < 2:
            continue
        display = group_display_name(gk, editions)
        dcf = display.casefold()
        if dcf == q or q == gk:
            band, score = 0, 0.0
        elif q in dcf or q in gk:
            band, score = 1, 0.0
        else:
            score = difflib.SequenceMatcher(None, q, dcf).ratio()
            if score < FUZZY_THRESHOLD:
                continue
            band = 2
        years = sorted(int(e["year"]) for e in editions)
        results.append((band, -score, -len(editions), gk, display, len(editions),
                        years[0], years[-1]))
    results.sort()
    return [{"group_key": gk, "display": display, "editions": n, "years": (y0, y1)}
            for _, _, _, gk, display, n, y0, y1 in results[:limit]]


def event_group_info(event_id: str) -> tuple[str, int] | None:
    """(group_key, число выпусков), если событие входит в серию из ≥2 выпусков."""
    groups = load_event_groups()
    eid = str(event_id)
    for gk, editions in groups.items():
        if any(e["event_id"] == eid for e in editions):
            return (gk, len(editions)) if len(editions) >= 2 else None
    return None


def contest_person_counts(df: pd.DataFrame) -> dict[str, int]:
    """Каноническое имя конкурса → число уникальных участников.

    Группировка по contest_canonical (итерация 9: JnJ/Jack'n'Jill/J&J —
    одна категория); если колонки нет (старые CSV) — по contest_name.
    Считает ЛИТЕРАЛЬНЫМ вызовом той же единственной функции подсчёта
    уникальных участников (event_persons) на подмножестве строк каждого
    конкурса — определение личности везде одинаково (правило VIZ_SPEC.md).
    """
    counts: dict[str, int] = {}
    if df.empty:
        return counts
    col = "contest_canonical" if "contest_canonical" in df.columns else "contest_name"
    for contest, sub in df.groupby(col):
        persons, _ = event_persons(sub)
        counts[str(contest)] = len(persons)
    return counts