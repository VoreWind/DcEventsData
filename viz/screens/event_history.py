"""Экран «История мероприятия» (VIZ_SPEC.md, V-итерация 5).

История серии (несколько выпусков одного ивента по годам): список выпусков
с кликом → экран 2; линейный график уникальных участников по выпускам;
география (stacked-бары стран/городов top-N + «Прочие» и «появились/исчезли»);
heatmap «год × категория».

Подсчёт — ТЕ ЖЕ единственные функции: итог уникальных участников выпуска —
event_persons, по категориям — contest_person_counts (внутри буквально вызывает
event_persons на подмножестве строк конкурса). Источник групп —
data/processed/event_groups.csv (python -m src.event_groups --write).
"""
from __future__ import annotations

from collections import Counter

import pandas as pd
import streamlit as st

from viz import charts, filters
from viz.data import DataStore

GEO_TOP_N = {"Страны": 8, "Города": 10}


@st.cache_resource(show_spinner=False)
def _edition_stats_cached(event_id: str, version: tuple) -> dict:
    """По выпускам: уникальные участники, гео-счётчики, числа по категориям."""
    persons, masked = filters.event_persons_for_event(event_id)
    countries = Counter(p["country"] for p in persons.values() if p["country"])
    cities = Counter(p["city"] for p in persons.values() if p["city"])
    contests = filters.contest_person_counts_for_event(event_id)
    return {"persons": len(persons), "masked": masked,
            "countries": countries, "cities": cities, "contests": contests}


def _edition_stats(edition: dict, store: DataStore) -> dict:
    """Статистика выпуска из DataFrame в памяти (пересчёта при кликах нет)."""
    return _edition_stats_cached(str(edition["event_id"]), store.version)


def _geo_changes(editions: list[dict], stats: list[dict],
                 field: str) -> tuple[list[str], list[str]]:
    """(появились, исчезли) — категории по первому/последнему выпуску присутствия."""
    firsts: dict[str, int] = {}
    lasts: dict[str, int] = {}
    for i, s in enumerate(stats):
        for cat in s[field]:
            firsts.setdefault(cat, i)
            lasts[cat] = i
    n = len(editions)
    appeared = [f"{cat} — с {editions[i]['year']} года"
                for cat, i in sorted(firsts.items(), key=lambda kv: kv[1]) if i > 0]
    disappeared = [f"{cat} — последний раз {editions[i]['year']}"
                   for cat, i in sorted(lasts.items(), key=lambda kv: kv[1]) if i < n - 1]
    return appeared, disappeared


def _edition_labels(editions: list[dict]) -> list[str]:
    """Подписи столбцов heatmap: дата начала; при совпадении дат — суффикс #2, #3…"""
    labels: list[str] = []
    seen: Counter = Counter()
    for e in editions:
        d = e["start_date"]
        seen[d] += 1
        labels.append(d if seen[d] == 1 else f"{d} №{seen[d]}")
    return labels


def render(group_key: str, store: DataStore) -> None:
    groups = filters.load_event_groups(store)
    editions = groups.get(group_key)
    if not editions:
        st.error(f"Серия {group_key!r} не найдена в event_groups.csv")
        return
    display = filters.group_display_name(group_key, editions)
    years = sorted({int(e["year"]) for e in editions})
    st.title(f"Серия: {display}")
    st.caption(f"{len(editions)} выпусков, {years[0]}–{years[-1]}")

    stats = [_edition_stats(e, store) for e in editions]

    # --- Выпуски по годам (клик → экран 2) ---
    st.subheader("Выпуски по годам")
    table = pd.DataFrame({
        "Год": [int(e["year"]) for e in editions],
        "Мероприятие": [e["name"] for e in editions],
        "Дата": [e["date"] for e in editions],
        "Город": [e["location"] for e in editions],
        "Уникальных участников": [s["persons"] for s in stats],
    })
    selection = st.dataframe(
        table, width="stretch", hide_index=True,
        on_select="rerun", selection_mode="single-row", key="history_editions",
    )
    rows = getattr(getattr(selection, "selection", None), "rows", None) or []
    if rows:
        st.session_state.selected_event = editions[int(rows[0])]
        filters.push_nav()  # снимок экрана истории — в стек («Назад» вернёт сюда)
        st.session_state.pending_screen = "event"
        st.rerun()
    st.caption("👇 Клик по выпуску открывает его экран мероприятия.")

    if len(editions) == 1:
        st.info("Серия состоит из одного выпуска — динамики нет.")
        return

    # --- Линейный график участников ---
    points = [{"date": e["start_date"], "label": e["name"], "participants": s["persons"]}
              for e, s in zip(editions, stats)]
    fig = charts.participants_line_chart(points)
    if fig is not None:
        st.plotly_chart(fig, width="stretch", key="chart_history_line")

    # --- География по выпускам ---
    st.subheader("География по выпускам")
    geo_field = st.radio("Показывать", ["Страны", "Города"], horizontal=True,
                         key="history_geo_field")
    field = "countries" if geo_field == "Страны" else "cities"
    items = [{"date": e["start_date"], "label": e["name"], "cat": cat, "n": n}
             for e, s in zip(editions, stats)
             for cat, n in s[field].items() if cat]
    if items:
        fig = charts.stacked_share_chart(items, f"Участники по {geo_field.lower()}",
                                         GEO_TOP_N[geo_field])
        if fig is not None:
            st.plotly_chart(fig, width="stretch", key="chart_history_geo")
        appeared, disappeared = _geo_changes(editions, stats, field)
        with st.expander("Что появилось и исчезло по годам"):
            st.markdown("**Появились:** " + ("; ".join(appeared) if appeared else "—"))
            st.markdown("**Исчезли:** " + ("; ".join(disappeared) if disappeared else "—"))
    else:
        st.warning("Географических данных по выпускам серии нет.")

    # --- Heatmap «год × категория» ---
    st.subheader("Год × категория (уникальные участники)")
    all_contests = sorted({c for s in stats for c in s["contests"]})
    if all_contests:
        labels = _edition_labels(editions)
        data = {label: {c: s["contests"].get(c, 0) for c in all_contests}
                for label, (e, s) in zip(labels, zip(editions, stats))}
        matrix = pd.DataFrame(data)  # строки — конкурсы, столбцы — выпуски
        fig = charts.category_heatmap(matrix)
        if fig is not None:
            st.plotly_chart(fig, width="stretch", key="chart_history_heatmap")
    else:
        st.info("Категории не найдены: у выпусков серии нет результатов.")