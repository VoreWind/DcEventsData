"""Экран 1 — «Мероприятия по годам» (VIZ_SPEC.md, V-итерация 1).

Диаграмма количества мероприятий по годам + таблица мероприятий за выбранный
год (название, дата, локация). Клик по строке таблицы → экран 2
(viz/screens/event_page.py, V-итерация 2).
"""
from __future__ import annotations

import html

import pandas as pd
import streamlit as st

from viz import charts, filters


def render(events: pd.DataFrame, year: int | None) -> None:
    st.title("danceconvention.net: мероприятия WSDC")
    if events.empty:
        st.warning("Нет мероприятий при выбранных фильтрах")
        return

    fig = charts.events_per_year_chart(events)
    if fig is None:
        st.warning("Нет данных для диаграммы")
    else:
        st.plotly_chart(fig, width="stretch")

    if year is None:
        return
    year_events = events[events["year"] == year]
    st.subheader(f"Мероприятия {year} года: {len(year_events)}")
    if year_events.empty:
        st.warning("За выбранный год мероприятий нет")
        return
    st.caption("👇 Кликните по строке таблицы ниже — откроется страница "
               "мероприятия (участники, места, география).")

    table = pd.DataFrame({
        "Название": [html.unescape(str(n)) for n in year_events["name"]],
        "Дата": [filters.date_range(s, e) for s, e
                 in zip(year_events["start_date"], year_events["end_date"])],
        "Локация": [html.unescape(str(loc)) for loc in year_events["location"]],
    })
    selection = st.dataframe(
        table, width="stretch", hide_index=True,
        on_select="rerun", selection_mode="single-row", key="by_year_table",
    )
    rows = getattr(getattr(selection, "selection", None), "rows", None) or []
    if not rows:
        return

    src = year_events.iloc[int(rows[0])]
    filters.push_nav()  # снимок экрана «года» — в стек («Назад» вернёт сюда)
    st.session_state.selected_event = filters.event_dict(src)
    st.session_state.pending_screen = "event"
    st.rerun()