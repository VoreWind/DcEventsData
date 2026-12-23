"""Экран 2 — «Мероприятие» (VIZ_SPEC.md, V-итерация 2).

Заголовок (название, дата, локация, ссылка), счётчики (уникальные участники,
категории, страны, города), диаграмма городов (top-10 + «Прочие»), диаграмма
стран, таблица участников (имя, страна, город; сортировка по лучшему месту —
решение пользователя 2026-12-22, столбцы «Категория» и «Лучшее место»
исключены, см. журнал VIZ_SPEC.md). Клик по имени → экран 3 (участник).

Краевые случаи (по спецификации): событие без результатов; событие без
гео-данных → предупреждающий placeholder; событие с < 3 участниками →
гео-диаграммы не строятся.
"""
from __future__ import annotations

from collections import Counter

import pandas as pd
import streamlit as st

from viz import charts, filters


def render(event: dict, store) -> None:
    st.title(f"Мероприятие: {event['name']}")
    st.caption(f"{event['date']} · {event['location']} · {event['country']} "
               f"· id {event['event_id']}")
    st.markdown(f"[Открыть страницу мероприятия на сайте]({event['url']})")

    df = filters.load_participants(str(event["event_id"]), store)
    if df.empty:
        st.info("Результатов нет: на мероприятии не было конкурсов или "
                "результаты не опубликованы.")
        return

    persons, masked_rows = filters.event_persons_for_event(str(event["event_id"]), store)
    total = len(persons)

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Участников (уникальных)", total)
    contest_col = ("contest_canonical" if "contest_canonical" in df.columns
                   else "contest_name")
    c2.metric("Категорий", df[contest_col].nunique())
    c3.metric("Стран", len({p["country"] for p in persons.values() if p["country"]}))
    c4.metric("Городов", len({p["city"] for p in persons.values() if p["city"]}))
    if masked_rows:
        st.caption(f"Строк с анонимными именами «***»: {masked_rows} — "
                   "в уникальных участниках не учитываются.")

    city_counts = Counter(p["city"] for p in persons.values())
    country_counts = Counter(p["country"] for p in persons.values())

    if total < 3:
        st.warning(f"Участников меньше трёх ({total}) — гео-диаграммы не строятся.")
    else:
        if any(city_counts.values()):
            fig = charts.city_top10_chart(city_counts)
            if fig is not None:
                st.plotly_chart(fig, width="stretch", key="chart_cities")
        else:
            st.warning("Гео-данные по городам отсутствуют — диаграмма не строится.")
        if any(country_counts.values()):
            fig = charts.country_chart(country_counts)
            if fig is not None:
                st.plotly_chart(fig, width="stretch", key="chart_countries")
        else:
            st.warning("Гео-данные по странам отсутствуют — диаграмма не строится.")

    st.subheader(f"Участники: {total}")
    ordered = sorted(
        persons.values(),
        key=lambda p: (p["best_rank"] is None,
                       p["best_rank"] if p["best_rank"] is not None else 0,
                       p["name"].casefold()),
    )
    table = pd.DataFrame({
        "Имя": [p["name"] for p in ordered],
        "Страна": [p["country"] or "—" for p in ordered],
        "Город": [p["city"] or "—" for p in ordered],
    })
    selection = st.dataframe(
        table, width="stretch", hide_index=True,
        on_select="rerun", selection_mode="single-row", key="event_participants",
    )
    rows = getattr(getattr(selection, "selection", None), "rows", None) or []
    if rows:
        person = ordered[int(rows[0])]
        filters.push_nav()  # снимок экрана мероприятия — в стек («Назад» вернёт сюда)
        st.session_state.selected_participant = {
            "person": person["person"],
            "name": person["name"],
            "best_rank": person["best_rank"],
            "event_id": str(event["event_id"]),
            "event_name": event["name"],
        }
        st.session_state.pending_screen = "participant"
        st.rerun()
    else:
        st.caption("Клик по имени открывает карточку участника (экран 3).")