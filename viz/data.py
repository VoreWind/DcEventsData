"""Однократная загрузка всех CSV в pandas-DataFrame (кэш по путь + mtime).

Все обращения к data/ сосредоточены здесь и происходят один раз на старте
приложения: app.main() вызывает load_all(), а экраны и фильтры работают
только с полученным DataStore в памяти — при кликах файловых операций нет.
"""
from __future__ import annotations

import csv
import os
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass

import pandas as pd
import streamlit as st

from src import city_normalize, constants
from src.dedupe import canonicalize

_EVENT_TEXT_COLUMNS = ("start_date", "end_date", "location", "country")
_CITY_COLUMNS = ("competitor_city", "partner_city")
_STATIC_FILES = (
    "processed/events.csv",
    "processed/event_groups.csv",
    "processed/name_map.csv",
    "processed/name_aliases.csv",
    "processed/contest_map.csv",
    "processed/city_map.csv",
    "processed/judge_verdicts_viz.csv",
    "needs_review.csv",
)
_KEY_TTL = 60


@dataclass(frozen=True)
class DataStore:
    """Все таблицы приложения в памяти + ключ версии всех CSV (путь, mtime)."""
    version: tuple[tuple[str, float], ...]
    events: pd.DataFrame
    event_groups: pd.DataFrame
    name_map: pd.DataFrame
    needs_review: pd.DataFrame
    contest_map: pd.DataFrame
    participants: pd.DataFrame
    participants_by_event: dict[str, pd.DataFrame]
    resolver: tuple[dict[str, str], Callable[[str], str]]
    city_display: dict[str, str]
    city_map: dict[str, str]
    judge_verdicts: pd.DataFrame  # judge_verdicts_viz.csv (итерация 18); пусто — файла нет

    def participants_of(self, event_id: str) -> pd.DataFrame:
        """DataFrame участников события без колонки event_id (пусто → пустой DataFrame)."""
        return self.participants_by_event.get(str(event_id), pd.DataFrame())


def normalize_city(raw: str, city_display: Mapping[str, str] | None = None,
                   city_map: Mapping[str, str] | None = None) -> str:
    """Город → нормализованное имя (реализация в src/city_normalize.py).

    Визуальный слой использует ту же функцию, что и CLI-аудит городов, —
    расхождения между экранами и отчётами исключены. city_map — решения
    decision=same из data/processed/city_map.csv (пустой, если файла нет).
    """
    return city_normalize.normalize_city(raw, city_display, city_map)


def build_city_map(city_map_df: pd.DataFrame) -> dict[str, str]:
    """city_map.csv → casefold-ключ города → каноническое имя (пусто, если файла нет)."""
    if city_map_df.empty or "city_key" not in city_map_df.columns:
        return {}
    return {str(key).casefold(): str(value)
            for key, value in zip(city_map_df["city_key"], city_map_df["city_canonical"])}


def build_city_display(participants: pd.DataFrame) -> dict[str, str]:
    """casefold-ключ города → самое частое написание во всех данных.

    Счёт собирает этот модуль (по DataFrame в памяти), а выбор имени — та же
    функция city_normalize.pick_display, что и в CLI-аудите городов: правила
    совпадают побайтово, расхождения экранов и отчётов исключены.
    """
    if participants.empty:
        return {}
    counts: Counter = Counter()
    columns = [participants[col].tolist() for col in _CITY_COLUMNS
               if col in participants.columns]
    for values in zip(*columns) if columns else ():
        for raw in values:
            city = normalize_city(raw or "")
            if city:
                counts[city] += 1
    return city_normalize.build_city_display(counts)


def _require_dir() -> None:
    if not constants.PROCESSED_DIR.is_dir():
        st.error(f"Нет {constants.PROCESSED_DIR} — данные не найдены: проверьте, "
                 "что в репозитории есть data/processed (на Streamlit Cloud — "
                 "git add data/processed && git commit && git push)")
        st.stop()


@st.cache_data(ttl=_KEY_TTL, show_spinner=False)
def file_keys() -> tuple[tuple[str, float], ...]:
    """Ключ всех CSV: кортеж (путь, mtime) для инвалидации кэшей по правке файла."""
    keys: list[tuple[str, float]] = []
    for rel in _STATIC_FILES:
        path = constants.DATA_DIR / rel
        if path.exists():
            keys.append((str(path), path.stat().st_mtime))
    with os.scandir(constants.PROCESSED_DIR) as entries:
        for entry in entries:
            if entry.name.startswith("participants_") and entry.name.endswith(".csv"):
                keys.append((entry.path, entry.stat(follow_symlinks=False).st_mtime))
    return tuple(sorted(keys))


@st.cache_data(show_spinner=False)
def _events_cached(path: str, mtime: float) -> pd.DataFrame:
    """events.csv → DataFrame; event_id — str, year — int64, пустые тексты → ''."""
    df = pd.read_csv(path, dtype={"event_id": str, "year": "int64"})
    for col in _EVENT_TEXT_COLUMNS:
        if col in df.columns:
            df[col] = df[col].fillna("").astype(str)
    return df


@st.cache_data(show_spinner=False)
def _text_table_cached(path: str, mtime: float) -> pd.DataFrame:
    """Простая таблица CSV: все значения — str, пустые не превращаются в NaN."""
    return pd.read_csv(path, dtype=str, keep_default_na=False)


@st.cache_data(show_spinner=False)
def _missing_table_cached(path: str) -> pd.DataFrame:
    """Пустая таблица для отсутствующего опционального CSV (обёртка кэша)."""
    return pd.DataFrame()


@st.cache_data(show_spinner=False)
def _participants_file_cached(path: str, mtime: float) -> pd.DataFrame:
    """Один participants_<id>.csv → DataFrame всех строк как str."""
    with open(path, encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame.from_records([{k: ("" if v is None else v)
                                       for k, v in row.items()} for row in rows])


@st.cache_data(show_spinner=False)
def _participants_all_cached(
        file_keys_tuple: tuple[tuple[str, float], ...]) -> pd.DataFrame:
    """Все participants-файлы → единый DataFrame в порядке(path, mtime)."""
    frames = [_participants_file_cached(path, mtime)
              for path, mtime in file_keys_tuple if "/participants_" in path]
    frames = [frame for frame in frames if not frame.empty]
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True, copy=False)


def _cached_table(path_str: str, mtime: float, loader) -> pd.DataFrame:
    if not path_str or mtime == 0.0:
        return _missing_table_cached(path_str)
    return loader(path_str, mtime)


def _build_resolver(name_map: pd.DataFrame,
                    needs_review: pd.DataFrame,
                    name_aliases: pd.DataFrame | None = None) -> tuple[dict[str, str], Callable[[str], str]]:
    """(raw→canonical, find слияний decision=same) — как в src/report.py.

    name_aliases.csv (итерация 15d/18): слияния raw→canonical из решений
    ревью имён. Порядок слияний ВАЖЕН: сначала needs_review.csv, потом
    алиасы — ровно как в report.build_person_resolver, иначе root'ы личностей
    разойдутся с person_canon датасета судей (judge_verdicts_viz.csv)."""
    canonical_of = dict(zip(name_map["raw_name"], name_map["canonical_name"]))
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:  # сжатие путей
            parent[x], x = root, parent[x]
        return root

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    for row in needs_review.itertuples(index=False, name=None):
        rec = dict(zip(needs_review.columns, row))
        if (rec.get("decision") or "").strip().lower() == "same":
            union(rec["name_a"], rec["name_b"])
    if name_aliases is not None and not name_aliases.empty:
        for row in name_aliases.itertuples(index=False, name=None):
            rec = dict(zip(name_aliases.columns, row))
            raw = canonicalize(rec.get("raw_name", ""))
            canon = rec.get("canonical_name", "")
            if raw and canon:
                union(raw, canonicalize(canon))
    return canonical_of, find


@st.cache_resource(show_spinner=False)
def _store_cached(keys: tuple[tuple[str, float], ...]) -> DataStore:
    """Собрать DataStore один раз на версию файлов, без копирования при кликах."""
    by_path = dict(keys)
    path_of = lambda rel: str(constants.DATA_DIR / rel)

    events_path = path_of("processed/events.csv")
    event_groups_path = path_of("processed/event_groups.csv")
    name_map_path = path_of("processed/name_map.csv")
    events = _cached_table(events_path, by_path.get(events_path, 0.0), _events_cached)
    # Выборка только страны EVENT_COUNTRY (решение пользователя 2026-12-28):
    # события и данные участников ограничиваются российскими мероприятиями.
    events = events[events["country"] == constants.EVENT_COUNTRY]
    selection_ids = set(events["event_id"])
    event_groups = _cached_table(event_groups_path, by_path.get(event_groups_path, 0.0),
                                 _text_table_cached)
    name_map = _cached_table(name_map_path, by_path.get(name_map_path, 0.0), _text_table_cached)
    review_path = path_of("needs_review.csv")
    needs_review = _cached_table(review_path, by_path.get(review_path, 0.0), _text_table_cached)
    contest_map_path = path_of("processed/contest_map.csv")
    contest_map = _cached_table(contest_map_path, by_path.get(contest_map_path, 0.0),
                                _text_table_cached)
    city_map_path = path_of("processed/city_map.csv")
    city_map_df = _cached_table(city_map_path, by_path.get(city_map_path, 0.0),
                                _text_table_cached)
    aliases_path = path_of("processed/name_aliases.csv")
    name_aliases = _cached_table(aliases_path, by_path.get(aliases_path, 0.0),
                                 _text_table_cached)
    judge_path = path_of("processed/judge_verdicts_viz.csv")
    judge_verdicts = _cached_table(judge_path, by_path.get(judge_path, 0.0),
                                   _text_table_cached)

    participant_keys = tuple(
        k for k in keys
        if "/participants_" in k[0]
        and k[0].rsplit("participants_", 1)[1].removesuffix(".csv") in selection_ids)
    participants = _participants_all_cached(participant_keys)
    if participants.empty:
        by_event: dict[str, pd.DataFrame] = {}
    else:
        by_event = {str(eid): frame.drop(columns=["event_id"])
                    for eid, frame in participants.groupby("event_id", sort=True)}
    return DataStore(
        version=keys,
        events=events,
        event_groups=event_groups,
        name_map=name_map,
        needs_review=needs_review,
        contest_map=contest_map,
        participants=participants,
        participants_by_event=by_event,
        resolver=_build_resolver(name_map, needs_review, name_aliases),
        city_display=build_city_display(participants),
        city_map=build_city_map(city_map_df),
        judge_verdicts=judge_verdicts,
    )


def load_all() -> DataStore:
    """Загрузить все CSV один раз через @st.cache_data и собрать DataFrame'ы."""
    _require_dir()
    keys = file_keys()
    by_path = dict(keys)
    path_of = lambda rel: str(constants.DATA_DIR / rel)

    events_path = path_of("processed/events.csv")
    if events_path not in by_path:
        st.error("Нет data/processed/events.csv — сначала выполните: "
                 "python -m src.fetch_events и python -m src.enrich_events --write")
        st.stop()
    name_map_path = path_of("processed/name_map.csv")
    if name_map_path not in by_path:
        st.error("Нет data/processed/name_map.csv — сначала выполните: python -m src.dedupe")
        st.stop()
    groups_path = path_of("processed/event_groups.csv")
    if groups_path not in by_path:
        st.error("Нет data/processed/event_groups.csv — сначала выполните: "
                 "python -m src.event_groups --write")
        st.stop()

    return _store_cached(keys)
