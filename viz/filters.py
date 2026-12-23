"""Загрузка данных и общие фильтры (VIZ_SPEC.md): «только Россия», селектор года.

Приложение только ЧИТАЕТ данные: все CSV загружаются один раз в viz.data
через @st.cache_data (ключ — путь + mtime) в pandas-DataFrame на старте;
фильтры и экраны работают только с этими DataFrame в памяти. Здесь же — ЕДИНАЯ
функция подсчёта уникальных участников события (event_persons), её используют
все экраны (правило VIZ_SPEC.md).
"""
from __future__ import annotations

import difflib
import html
import re
from collections import Counter, defaultdict

import pandas as pd
import streamlit as st

from src import constants
from src.dedupe import canonicalize
from viz import data

EVENTS_CSV = constants.PROCESSED_DIR / "events.csv"
RUSSIA = "RU"
_TEXT_COLUMNS = ("start_date", "end_date", "location", "country")


def _store(store: data.DataStore | None = None) -> data.DataStore:
    return store if store is not None else data.load_all()


def load_events(store: data.DataStore | None = None) -> pd.DataFrame:
    """events.csv из загруженного на старте DataStore; event_id — str, year — int64."""
    return _store(store).events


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


def normalize_city(raw: str, city_display=None, city_map=None) -> str:
    """Лёгкая нормализация города (VIZ_SPEC, V-итерация 2; V-итерация 7 — регистр).

    Реализация и словарь отображаемых имён живут в viz/data.py (слой данных);
    здесь — ре-экспорт, чтобы вызовы viz.filters.normalize_city не менялись.
    """
    return data.normalize_city(raw, city_display, city_map)


def get_person_resolver(store: data.DataStore | None = None):
    """(raw→canonical, find слияний decision=same) — как в src/report.py.

    Единый источник определений личности для всех экранов; кэш
    инвалидируется изменением name_map.csv или needs_review.csv.
    """
    return _store(store).resolver


def load_participants(event_id: str,
                      store: data.DataStore | None = None) -> pd.DataFrame:
    """participants_<event_id>.csv из DataStore (все значения — str)."""
    return _store(store).participants_of(str(event_id))


def event_persons(df: pd.DataFrame, resolver=None, city_display=None,
                  city_map=None) -> tuple[dict[str, dict], int]:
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
    canonical_of, find = resolver if resolver is not None else get_person_resolver()

    names: dict[str, Counter] = defaultdict(Counter)
    cities: dict[str, Counter] = defaultdict(Counter)
    countries: dict[str, Counter] = defaultdict(Counter)
    best: dict[str, int] = {}
    category_of: dict[str, str] = {}
    placements: Counter = Counter()
    masked_rows = 0

    def column(field: str) -> list:
        return df[field].tolist() if field in df.columns else [""] * len(df)

    comp_names = column("competitor_name")
    comp_cities = column("competitor_city")
    comp_countries = column("competitor_country")
    part_names = column("partner_name")
    part_cities = column("partner_city")
    part_countries = column("partner_country")
    ranks = column("rank")
    contest_canonicals = column("contest_canonical")
    contest_names = column("contest_name")

    for i in range(len(df)):
        row_masked = False
        for name_raw, city_raw, country_raw in (
                (comp_names[i], comp_cities[i], comp_countries[i]),
                (part_names[i], part_cities[i], part_countries[i])):
            name = (name_raw or "").strip()
            if not name:
                continue
            if MASK_MARKER in name:
                row_masked = True
                continue
            person = find(canonical_of.get(name) or canonicalize(name))
            names[person][name] += 1
            city = normalize_city(city_raw or "", city_display, city_map)
            if city:
                cities[person][city] += 1
            country = (country_raw or "").strip()
            if country and country != MASK_MARKER * 2:
                countries[person][country] += 1
            rank_raw = (ranks[i] or "").strip()
            if rank_raw.isdigit():
                rank = int(rank_raw)
                placements[person] += 1
                if person not in best or rank < best[person]:
                    best[person] = rank
                    category_of[person] = (contest_canonicals[i] or contest_names[i] or "")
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


@st.cache_resource(show_spinner=False)
def _event_persons_cached(event_id: str, version: tuple):
    """Кэш результата ЕДИНОЙ функции event_persons по одному событию."""
    store = data.load_all()
    return event_persons(store.participants_of(event_id), store.resolver,
                         store.city_display, store.city_map)


def event_persons_for_event(event_id: str,
                            store: data.DataStore | None = None) -> tuple[dict[str, dict], int]:
    """Уникальные участники события через event_persons, без пересчёта при кликах."""
    return _event_persons_cached(str(event_id), _store(store).version)


# ---------- Глобальный индекс участника (экран 3, V-итерация 3) ----------

_MENTION_COLUMNS = (
    "event_id", "competitor_name", "partner_name", "contest_name",
    "contest_canonical", "division_type", "round_name", "is_final", "rank",
    "competitor_city", "competitor_country", "partner_city", "partner_country",
)


@st.cache_resource(show_spinner=False)
def _mentions_index_cached(version: tuple) -> dict[str, list[dict]]:
    """Индекс упоминаний из единого participants-DataFrame DataStore."""
    store = data.load_all()
    if store.participants.empty:  # нет ни одного participants-файла
        return {}
    canonical_of, find = store.resolver
    index: dict[str, list[dict]] = defaultdict(list)
    frame = store.participants[list(_MENTION_COLUMNS)]
    columns = [frame[col].tolist() for col in _MENTION_COLUMNS]
    for values in zip(*columns):
        row = dict(zip(_MENTION_COLUMNS, values))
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
                "event_id": row["event_id"],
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


def load_mentions_index(store: data.DataStore | None = None) -> dict[str, list[dict]]:
    """Однократный проход всех participants: личность → список упоминаний.

    Упоминание = одна строка файла, где имя личности встречается в
    competitor_name или partner_name (маски «***» пропущены). Поля упоминания:
    event_id, side ("competitor"/"partner"), name (сырое написание),
    partner (сырое имя второй стороны пары, "" если нет/замаскировано),
    contest_name, contest_canonical (итерация 9: каноническое название
    конкурса, JnJ-семейство схлопнуто), division_type, round_name, is_final,
    rank (int или None), city, country (сырые значения как в CSV).
    """
    return _mentions_index_cached(_store(store).version)


@st.cache_resource(show_spinner=False)
def _person_display_names_cached(version: tuple) -> dict[str, dict]:
    """Личность → {"display": имя для показа, "variants": множество сырых написаний}."""
    index = load_mentions_index()
    out: dict[str, dict] = {}
    for person, mentions in index.items():
        counter = Counter(m["name"] for m in mentions)
        out[person] = {
            "display": html.unescape(counter.most_common(1)[0][0]),
            "variants": set(counter),
        }
    return out


def person_display_names(store: data.DataStore | None = None) -> dict[str, dict]:
    """Отображаемое имя — самое частое написание личности во всех данных."""
    return _person_display_names_cached(_store(store).version)


@st.cache_resource(show_spinner=False)
def _needs_review_by_person_cached(version: tuple) -> dict[str, list[dict]]:
    """Личность → пары из needs_review.csv: {"pair": (a, b), "reason", "decision"}."""
    store = data.load_all()
    if store.needs_review.empty:  # файла нет — дублей не показываем (прежнее поведение)
        return {}
    _, find = store.resolver
    by_person: dict[str, list[dict]] = defaultdict(list)
    frame = store.needs_review
    columns = [frame[col].tolist() for col in ("name_a", "name_b", "reason", "decision")]
    for a, b, reason, decision in zip(*columns):
        item = {"pair": (a, b),
                "reason": reason or "",
                "decision": (decision or "").strip().lower()}
        root_a = find(a)
        by_person[root_a].append(item)
        root_b = find(b)
        if root_b != root_a:
            by_person[root_b].append(dict(item))
    return dict(by_person)


def load_needs_review_by_person(store: data.DataStore | None = None) -> dict[str, list[dict]]:
    """Личность → пары из data/needs_review.csv: {"pair": (a, b), "reason", "decision"}."""
    return _needs_review_by_person_cached(_store(store).version)


FUZZY_THRESHOLD = 0.6


@st.cache_resource(show_spinner=False)
def _search_persons_cached(query: str, version: tuple, limit: int) -> list[dict]:
    """Поиск личности по имени: точное совпадение > подстрока > difflib-сходство."""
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


def search_persons(query: str, store: data.DataStore | None = None,
                   limit: int = 10) -> list[dict]:
    """Поиск личности по имени: точное совпадение > подстрока > difflib-сходство."""
    return _search_persons_cached(query, _store(store).version, limit)


# ---------- История мероприятия (экран «history», V-итерация 5) ----------

EVENT_GROUPS_CSV = constants.PROCESSED_DIR / "event_groups.csv"


@st.cache_resource(show_spinner=False)
def _event_groups_cached(version: tuple) -> dict[str, list[dict]]:
    """group_key → список выпусков серии (словари events.csv, хронологически)."""
    store = data.load_all()
    ev_by_id = {r["event_id"]: event_dict(r) for _, r in store.events.iterrows()}
    groups: dict[str, list[dict]] = defaultdict(list)
    for row in store.event_groups.itertuples(index=False, name=None):
        rec = dict(zip(store.event_groups.columns, row))
        ev = ev_by_id.get(rec["event_id"])
        if ev is not None:
            groups[rec["group_key"]].append(ev)
    for evs in groups.values():
        evs.sort(key=lambda e: (e["start_date"], e["event_id"]))
    return dict(groups)


def load_event_groups(store: data.DataStore | None = None) -> dict[str, list[dict]]:
    """group_key → список выпусков серии (словари events.csv, хронологически)."""
    return _event_groups_cached(_store(store).version)


def group_display_name(group_key: str, editions: list[dict]) -> str:
    """Отображаемое имя серии: имя последнего выпуска без года."""
    latest = max(editions, key=lambda e: (e["year"], e["start_date"]))
    name = re.sub(r"\b(19|20)\d{2}\b", "", latest["name"])
    name = re.sub(r"'\d{2}", "", name)
    name = re.sub(r"[\s–—\-_:]+$", "", name).strip()
    return name or latest["name"]


@st.cache_resource(show_spinner=False)
def _search_event_groups_cached(query: str, version: tuple, limit: int) -> list[dict]:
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


def search_event_groups(query: str, store: data.DataStore | None = None,
                        limit: int = 10) -> list[dict]:
    """Поиск серии по названию: точное > подстрока > difflib; только серии ≥2 выпусков."""
    return _search_event_groups_cached(query, _store(store).version, limit)


@st.cache_resource(show_spinner=False)
def _event_group_info_cached(event_id: str, version: tuple) -> tuple[str, int] | None:
    """(group_key, число выпусков), если событие входит в серию из ≥2 выпусков."""
    groups = load_event_groups()
    eid = str(event_id)
    for gk, editions in groups.items():
        if any(e["event_id"] == eid for e in editions):
            return (gk, len(editions)) if len(editions) >= 2 else None
    return None


def event_group_info(event_id: str,
                     store: data.DataStore | None = None) -> tuple[str, int] | None:
    """(group_key, число выпусков), если событие входит в серию из ≥2 выпусков."""
    return _event_group_info_cached(str(event_id), _store(store).version)


@st.cache_resource(show_spinner=False)
def _contest_person_counts_cached(event_id: str, version: tuple) -> dict[str, int]:
    """Каноническое имя конкурса → число уникальных участников (кэш по событию)."""
    store = data.load_all()
    return contest_person_counts(store.participants_of(event_id), store.resolver,
                                 store.city_display, store.city_map)


def contest_person_counts_for_event(event_id: str,
                                    store: data.DataStore | None = None) -> dict[str, int]:
    """Подсчёт по категориям события через contest_person_counts → event_persons."""
    return _contest_person_counts_cached(str(event_id), _store(store).version)


def contest_person_counts(df: pd.DataFrame, resolver=None, city_display=None,
                          city_map=None) -> dict[str, int]:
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
        persons, _ = event_persons(sub, resolver, city_display, city_map)
        counts[str(contest)] = len(persons)
    return counts
