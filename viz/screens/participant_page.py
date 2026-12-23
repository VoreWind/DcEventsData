"""Экран 3 — «Участник» (VIZ_SPEC.md, V-итерация 3).

Карточка (имя, последнее известное страна/город, число мероприятий), тайлайн
участия (стилизованная таблица: год → мероприятие → категория → место; 1-е места
выделены цветом, результаты из финалов помечены звёздочкой «★» рядом с местом),
«Лучшие выступления» (топ-5, та же пометка), распределение мест (бары по
спецификации: 1-е / 2-е / 3-е / финалы / участие), блок дублей из
needs_review.csv (трёхсостояний: same — слиты, different — разные люди,
неопределённые — «возможный дубль»; решение пользователя 2026-12-22).
"""
from __future__ import annotations

import html

import pandas as pd
import streamlit as st

from viz import charts, filters
from viz.data import DataStore

TOP_PERFORMANCES_N = 5
TIMELINE_HEIGHT = 420
PODIUM_COLOR = "#d4edda"  # зелёная подсветка 1-х мест в тайлайне
FINAL_STAR = " ★"         # пометка «результат из финала» рядом с местом


def format_rank(m: dict) -> str:
    """Место с пометкой финала: '2 ★' (из финала) или просто '2'; без места — '—'."""
    if m["rank"] is None:
        return "—"
    rank = str(m["rank"])
    return f"{rank}{FINAL_STAR}" if m["is_final"] else rank


@st.cache_resource(show_spinner=False)
def _event_meta_cached(version: tuple) -> dict[str, dict]:
    """event_id → {year, name, start_date} из events.csv в памяти."""
    from viz import data
    events = data.load_all().events
    return {eid: {"year": int(year), "name": str(name), "start_date": str(start_date)}
            for eid, year, name, start_date
            in zip(events["event_id"], events["year"], events["name"], events["start_date"])}


def _event_meta(store: DataStore) -> dict[str, dict]:
    """event_id → {year, name, start_date} из events.csv."""
    return _event_meta_cached(store.version)


def _latest_known(mentions: list[dict], city_display=None, city_map=None) -> tuple[str, str]:
    """(страна, город) по самому позднему упоминанию с непустым/незамаскированным значением."""
    country = next((m["country"] for m in reversed(mentions)
                    if (m["country"] or "").strip() not in ("", "**")), "")
    city = next((filters.normalize_city(m["city"], city_display, city_map)
                 for m in reversed(mentions)
                 if filters.normalize_city(m["city"], city_display, city_map)), "")
    return country, city


def _duplicates_block(person: str, store: DataStore) -> None:
    """Блок дублей/вариантов из needs_review.csv (трёхсостояний)."""
    pairs = filters.load_needs_review_by_person(store).get(person, [])
    if not pairs:
        return
    undecided = [p for p in pairs if p["decision"] not in ("same", "different")]
    label = f"Дубликаты/варианты ({len(pairs)})"
    if undecided:
        label = f"⚠ Возможный дубль — дубликаты/варианты ({len(pairs)})"
    with st.expander(label, expanded=bool(undecided)):
        for p in pairs:
            a, b = p["pair"]
            decision = p["decision"]
            if decision == "same":
                st.markdown(f"Слиты в одну личность: «{a}» ↔ «{b}» (решение: same)")
            elif decision == "different":
                st.caption(f"Разные люди: «{a}» ↔ «{b}» (решение: different)")
            else:
                st.markdown(f"⚠ Возможный дубль: «{a}» ↔ «{b}» (решение не принято)")


def _timeline(mentions: list[dict], meta: dict, store: DataStore) -> None:
    st.subheader("Тайлайн участия")
    st.caption("👇 Кликните по строке тайлайна — откроется это мероприятие "
               "(экран 2).")
    rows = []
    for m in mentions:
        e = meta.get(m["event_id"], {})
        rows.append({
            "Год": e.get("year", "?"),
            "Мероприятие": html.unescape(str(e.get("name", m["event_id"]))),
            "Категория": html.unescape(m.get("contest_canonical") or m["contest_name"]),
            "Место": format_rank(m),
        })
    timeline = pd.DataFrame(rows)

    def _highlight_rank(column: pd.Series) -> list[str]:
        # Styler требует полное CSS-правило, а не голое значение цвета;
        # 1-е место подсвечиваем с учётом возможного хвоста «★»
        return [f"background-color: {PODIUM_COLOR};"
                if v in ("1", "1 ★") else "" for v in column]

    styled = timeline.style.apply(_highlight_rank, subset=["Место"])
    selection = st.dataframe(
        styled, width="stretch", hide_index=True, height=TIMELINE_HEIGHT,
        on_select="rerun", selection_mode="single-row", key="participant_timeline",
    )
    rows_sel = getattr(getattr(selection, "selection", None), "rows", None) or []
    if not rows_sel:
        return
    event_id = mentions[int(rows_sel[0])]["event_id"]
    events_df = filters.load_events(store)
    row = events_df[events_df["event_id"] == event_id]
    if row.empty:  # такого быть не должно: упоминание пришло из файла события
        st.warning(f"Мероприятие {event_id} не найдено в events.csv")
        return
    filters.push_nav()  # снимок экрана участника — в стек («Назад» вернёт сюда)
    st.session_state.selected_event = filters.event_dict(row.iloc[0])
    st.session_state.pending_screen = "event"
    st.rerun()


def _top_performances(ranked: list[dict], meta: dict) -> None:
    st.subheader("Лучшие выступления")
    if not ranked:
        st.info("Результатов с местом в данных нет.")
        return
    top = sorted(ranked, key=lambda m: (m["rank"],
                                        meta.get(m["event_id"], {}).get("start_date", ""),
                                        m["event_id"]))[:TOP_PERFORMANCES_N]
    table = pd.DataFrame({
        "Мероприятие": [html.unescape(str(meta.get(m["event_id"], {}).get("name", "?"))) for m in top],
        "Категория": [html.unescape(m.get("contest_canonical") or m["contest_name"]) for m in top],
        "Место": [format_rank(m) for m in top],
        "Год": [meta.get(m["event_id"], {}).get("year", "?") for m in top],
    })
    st.dataframe(table, width="stretch", hide_index=True)


def _rank_distribution(ranked: list[dict]) -> None:
    st.subheader("Распределение мест")
    counts = {
        "1-е": sum(1 for m in ranked if m["rank"] == 1),
        "2-е": sum(1 for m in ranked if m["rank"] == 2),
        "3-е": sum(1 for m in ranked if m["rank"] == 3),
        "Финалы": sum(1 for m in ranked if m["is_final"]),
        "Участие": len(ranked),
    }
    fig = charts.rank_distribution_chart(counts)
    if fig is not None:
        st.plotly_chart(fig, width="stretch", key="chart_ranks")
    st.caption("Финалы — подмножество результатов с местом; «Участие» — все места "
               "во всех мероприятиях. Категории пересекаются (это не непересекающиеся доли).")


def render(person: str, store: DataStore) -> None:
    """Экран участника по ключу личности (person_id из индекса упоминаний)."""
    index = filters.load_mentions_index(store)
    info = filters.person_display_names(store).get(person)
    if info is None:
        st.error(f"Нет данных по участнику {person!r}: нет упоминаний в participants_*.csv")
        return
    mentions = index.get(person, [])
    meta = _event_meta(store)
    mentions = sorted(mentions, key=lambda m: (meta.get(m["event_id"], {}).get("start_date", ""),
                                               m["event_id"]))
    ranked = [m for m in mentions if m["rank"] is not None]

    st.title(f"Участник: {info['display']}")
    events_count = len({m["event_id"] for m in mentions})
    country, city = _latest_known(mentions, store.city_display, store.city_map)
    c1, c2, c3 = st.columns(3)
    c1.metric("Мероприятий", events_count)
    c2.metric("Результатов с местом", len(ranked))
    c3.metric("Финалов", sum(1 for m in ranked if m["is_final"]))
    if mentions:
        st.caption(f"Страна/город (последнее известное): {country or '—'}, {city or '—'} · "
                   f"первое мероприятие: {meta.get(mentions[0]['event_id'], {}).get('start_date', '?')} · "
                   f"последнее: {meta.get(mentions[-1]['event_id'], {}).get('start_date', '?')}")
    _duplicates_block(person, store)

    if not mentions:
        st.info("Участник не найден в данных мероприятий.")
        return
    _timeline(mentions, meta, store)
    _top_performances(ranked, meta)
    _rank_distribution(ranked)