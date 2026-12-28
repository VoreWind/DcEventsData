"""Точка входа визуализации DcContests — навигация и роутинг экранов (VIZ_SPEC.md).

Запуск (из корня проекта):
    streamlit run viz/app.py

Переходы через st.session_state: выбор года → список мероприятий → клик по
мероприятию → экран 2 → клик по участнику → экран 3 → клик по мероприятию в
тайлайне → экран 2 другого события → …; «Назад» на вложенных экранах идёт по
стеку nav_stack (полный цикл без перезапуска — V-итерация 4). Реализованы
экраны 1–3 (V-итерации 1–3 по VIZ_SPEC.md); дополнительный вход на экран 3 —
поиск участника по имени в сайдбаре; экран «История мероприятия» (V-итерация 5,
серии выпусков по годам) — поиск серии в сайдбаре или кнопка на экране 2.

Грабли: st.session_state.screen нельзя менять ПОСЛЕ создания radio(key="screen")
в том же прогоне — переходы идут через pending_screen, который применяется в
начале скрипта до создания виджетов сайдбара. Стек nav_stack пишут сами экраны
при переходах по кликам (они выполняются после создания radio).
"""
from __future__ import annotations

import sys
from pathlib import Path

# При `streamlit run viz/app.py` в sys.path попадает только viz/, а не корень
# проекта — добавляем корень, чтобы работали импорты viz.* и src.constants.
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import streamlit as st

from viz import data, filters

SCREEN_LABELS = {
    "by_year": "Мероприятия по годам",
    "event": "Мероприятие",
    "participant": "Участник",
    "history": "История мероприятия",
}


def init_state() -> None:
    st.session_state.setdefault("screen", "by_year")
    st.session_state.setdefault("selected_event", None)
    st.session_state.setdefault("selected_participant", None)
    st.session_state.setdefault("selected_group", None)
    st.session_state.setdefault("nav_stack", [])


def goto(screen: str) -> None:
    """Переход на экран: снимок текущего экрана — в стек, переход — в следующем прогоне."""
    current = st.session_state.get("screen", "by_year")
    if current != screen:
        filters.push_nav()
    st.session_state.pending_screen = screen
    st.rerun()


def go_back() -> None:
    """«Назад»: снять вершину стека и ВОССТАНОВИТЬ экран и его контекст.

    Контекст (selected_event / selected_participant) — общие слоты, их затирает
    следующий переход; без восстановления «назад» показал бы последнего
    выбранного участника/событие вместо тех, к которым вёл стек (баг цикла V4).
    Пустой стек → by_year.
    """
    stack = st.session_state.setdefault("nav_stack", [])
    if stack:
        entry = stack.pop()
        if "event" in entry:
            st.session_state.selected_event = entry["event"]
        if "participant" in entry:
            st.session_state.selected_participant = entry["participant"]
        target = entry["screen"]
    else:
        target = "by_year"
    st.session_state.pending_screen = target
    st.rerun()


def render_sidebar(store: data.DataStore):
    """Сайдбар: навигация по экранам + общие фильтры. Возвращает (screen, events, year)."""
    pending = st.session_state.pop("pending_screen", None)
    if pending is not None:
        st.session_state.screen = pending

    st.sidebar.title("DcContests")
    screen = st.sidebar.radio(
        "Экран", list(SCREEN_LABELS),
        format_func=lambda s: SCREEN_LABELS[s], key="screen",
    )

    # Выборка всегда только страны constants.EVENT_COUNTRY (фильтр на уровне
    # данных, viz/data.py) — отдельный чекбокс «Только Россия» больше не нужен.
    events = filters.load_events(store)
    year = filters.year_selector(events)

    st.sidebar.header("Поиск участника")
    query = st.sidebar.text_input("Имя участника", key="person_query",
                                  placeholder="напр. Катунин")
    if query.strip():
        matches = filters.search_persons(query, store)
        if not matches:
            st.sidebar.caption("Совпадений нет")
        else:
            options = [f"{m['name']} · {m['events']} мер." for m in matches]
            selected = st.sidebar.selectbox("Совпадения", options, key="person_match")
            if st.sidebar.button("Открыть участника", key="open_person"):
                match = matches[options.index(selected)]
                st.session_state.selected_participant = {
                    "person": match["person"],
                    "name": match["name"],
                }
                goto("participant")

    st.sidebar.header("История мероприятия")
    group_query = st.sidebar.text_input("Название серии", key="history_query",
                                        placeholder="напр. Шуба Дуба")
    if group_query.strip():
        group_matches = filters.search_event_groups(group_query, store)
        if not group_matches:
            st.sidebar.caption("Совпадений нет")
        else:
            group_options = [
                f"{m['display']} · {m['editions']} вып. ({m['years'][0]}–{m['years'][1]})"
                for m in group_matches]
            selected_group = st.sidebar.selectbox("Совпадения", group_options,
                                                  key="history_match")
            if st.sidebar.button("Открыть историю", key="open_history"):
                st.session_state.selected_group = \
                    group_matches[group_options.index(selected_group)]["group_key"]
                goto("history")
    return screen, events, year


def render_event_screen(store: data.DataStore) -> None:
    ev = st.session_state.selected_event
    if not ev:
        st.info("Мероприятие не выбрано: перейдите на «Мероприятия по годам» "
                "и кликните строку таблицы.")
        if st.button("← Назад к списку мероприятий"):
            goto("by_year")
        return
    from viz.screens import event_page
    event_page.render(ev, store)
    ginfo = filters.event_group_info(ev["event_id"], store)
    if ginfo:
        group_key, n_editions = ginfo
        editions = filters.load_event_groups(store)[group_key]
        display = filters.group_display_name(group_key, editions)
        if st.button(f"История серии «{display}» ({n_editions} выпусков)"):
            st.session_state.selected_group = group_key
            goto("history")
    stack = st.session_state.get("nav_stack") or []
    back_to = stack[-1]["screen"] if stack else "by_year"
    label = ("← Назад к участнику" if back_to == "participant"
             else "← Назад к списку мероприятий")
    if st.button(label):
        go_back()


def render_history_screen(store: data.DataStore) -> None:
    group_key = st.session_state.get("selected_group")
    if group_key:
        from viz.screens import event_history
        event_history.render(group_key, store)
    else:
        st.title("История мероприятия")
        st.info("Серия не выбрана: используйте поиск в сайдбаре или кнопку "
                "«История серии» на экране мероприятия.")
    if st.button("← Назад"):
        go_back()


def render_participant_screen(store: data.DataStore) -> None:
    person = st.session_state.selected_participant or {}
    person_id = person.get("person")
    if person_id:
        from viz.screens import participant_page
        participant_page.render(person_id, store)
    elif person.get("name"):
        st.title(f"Участник: {person['name']}")
        st.info("Не удалось открыть карточку участника: выберите его через поиск "
                "в сайдбаре или кликом по имени в таблице мероприятия.")
    else:
        st.title("Участник")
        st.info("Участник не выбран: используйте поиск в сайдбаре или клик по имени "
                "в таблице мероприятия на экране «Мероприятие».")
    if st.button("← Назад"):
        go_back()


def main() -> None:
    st.set_page_config(page_title="DcContests — статистика мероприятий danceconvention.net",
                       page_icon="💃", layout="wide")
    init_state()
    store = data.load_all()
    screen, events, year = render_sidebar(store)

    if screen == "event":
        render_event_screen(store)
    elif screen == "participant":
        render_participant_screen(store)
    elif screen == "history":
        render_history_screen(store)
    else:
        from viz.screens import by_year
        by_year.render(events, year)


main()