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

from src import constants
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


_JUDGE_ROUND_LABELS = {"prelim": "Отбор", "semi": "Полуфинал",
                       "final": "Финал", "synthetic": "—"}


def _judge_verdict_label(v: str) -> str:
    if v.startswith("place:"):
        return f"{v.split(':', 1)[1]}-е место"
    return {"yes": "да", "alt": "alt", "no": "нет"}.get(v, v)


def _judge_result_label(v: str) -> str:
    if v.startswith("place:"):
        return f"{v.split(':', 1)[1]}-е место"
    return {"callback": "проход", "alt": "alt", "no": "не проходит"}.get(v, v)


def _judge_display_of(frame: pd.DataFrame) -> str:
    """Первое непустое имя судьи в подкадре (после дедупликации judge_name
    одинаков во всех строках одного judge_key)."""
    if frame.empty or "judge_name" not in frame.columns:
        return ""
    for val in frame["judge_name"]:
        s = str(val).strip()
        if s:
            return s
    return ""


def _judge_key_label(key: str) -> str:
    """Отображение ключа судьи без имени: code:X → «код X» (имена подставит
    needs_review_judge_codes.csv при следующем пересборке датасета)."""
    if key.startswith("code:") and len(key) > 5:
        return f"код {key.split(':', 1)[1]}"
    return key or "—"


def _judging_block(person: str, store: DataStore) -> None:
    """Как судьи оценивали ЭТОГО танцора (итерация 18 PLAN.md).

    Данные: judge_verdicts_viz.csv (src.judge_dataset --build); person_canon =
    личность отчёта (root резолвера — тот же резолвер, что и у страницы,
    включая name_aliases.csv). Группировка судей — по judge_key (дедупликация
    имён: «Ilmira Galieva» = «Ильмира Галиева» — одна строка, 2026-12-29);
    старый файл без judge_key — фолбэк на judge_name. Synthetic-«нет»
    (примечание 1) учитываются как обычные «нет» — решение пользователя
    2026-12-29. Чекбокс «Только рейтинговые номинации» (итерация 19, по
    умолчанию выключен) фильтрует сводку и детализацию по contest_canonical ∈
    constants.RATING_JNJ_CANONICAL. Блок скрывается, если файла нет или по
    личности нет вердиктов (Cloud не падает на рассинхроне)."""
    dv = store.judge_verdicts
    if dv.empty or "person_canon" not in dv.columns:
        return
    mine = dv[dv["person_canon"] == person]
    if mine.empty:
        return
    meta = _event_meta(store)
    # «Только рейтинговые» (итерация 19): рейтинговые = JnJ {Newcomer, Novice,
    # Intermediate, Advanced, All Star} и их написания (канон contest_map;
    # Newcomer ≡ Novice слит детерминированно, итерация 9); набор —
    # constants.RATING_JNJ_CANONICAL (решение пользователя 2026-12-29,
    # включая «Advanced All Star»). По умолчанию ВЫКЛЮЧЕН.
    rating_only = False
    if "contest_canonical" in mine.columns:
        rating_only = st.checkbox(
            "Только рейтинговые номинации "
            "(JnJ: Newcomer/Novice/Intermediate/Advanced/All Star)",
            value=False, key="judging_rating_only")
    else:
        st.caption("Фильтр «только рейтинговые» недоступен: в выжимке нет "
                   "колонки contest_canonical — пересоберите датасет "
                   "(python -m src.judge_dataset --build) и задеплойте витрину.")
    view = mine
    if rating_only:
        view = mine[mine["contest_canonical"].isin(constants.RATING_JNJ_CANONICAL)]
        if view.empty:
            st.info("У этого танцора нет вердиктов в рейтинговых номинациях.")
            return
    with st.expander(f"Судейство ({len(view)} вердиктов)", expanded=False):
        selection = view[view["round_kind"].isin(("prelim", "semi", "synthetic"))]
        finals = view[view["round_kind"] == "final"]
        key_col = "judge_key" if "judge_key" in mine.columns else "judge_name"
        judges = sorted(set(selection[key_col]) | set(finals[key_col]))
        summary_rows: list[tuple[tuple, dict]] = []
        norm_by_judge: dict[str, float] = {}
        display_by_key: dict[str, str] = {}
        for jkey in judges:
            sj = selection[selection[key_col] == jkey]
            fj = finals[finals[key_col] == jkey]
            display = (_judge_display_of(sj) or _judge_display_of(fj)
                       or _judge_key_label(jkey))
            display_by_key[jkey] = display
            yes = int((sj["verdict_norm"] == "yes").sum())
            alt = int((sj["verdict_norm"] == "alt").sum())
            no = int((sj["verdict_norm"] == "no").sum())
            places: list[float] = []
            norms: list[float] = []
            for row in fj.itertuples(index=False, name=None):
                rec = dict(zip(fj.columns, row))
                verdict = str(rec.get("verdict_norm", ""))
                if not verdict.startswith("place:"):
                    continue
                place = float(verdict.split(":", 1)[1])
                places.append(place)
                try:
                    n_couples = int(rec.get("n_couples") or 0)
                except ValueError:
                    n_couples = 0
                if n_couples:
                    norms.append(place / n_couples)
            mean_place = sum(places) / len(places) if places else None
            mean_norm = sum(norms) / len(norms) if norms else None
            if mean_norm is not None:
                norm_by_judge[jkey] = mean_norm
            row = {
                "Судья": display, "Да": yes, "Alt": alt, "Нет": no,
                # строки, а не float: смешанный float/"—" ломает Arrow-конверсию
                # столбца (streamlit превращал бы его в строки целиком)
                "Ср. место в финалах": f"{mean_place:.2f}" if mean_place is not None else "—",
                "Ср. нормир. место": f"{mean_norm:.3f}" if mean_norm is not None else "—",
                "Финалов": int(fj["round_id"].nunique()),
            }
            summary_rows.append(((mean_norm if mean_norm is not None else 9e9, jkey), row))
        summary_rows.sort(key=lambda pair: pair[0])
        st.dataframe(pd.DataFrame([row for _, row in summary_rows]),
                     width="stretch", hide_index=True,
                     height=min(35 * len(summary_rows) + 38, 420))
        if norm_by_judge:
            soft = min(norm_by_judge, key=norm_by_judge.get)
            strict = max(norm_by_judge, key=norm_by_judge.get)
            soft_name = display_by_key.get(soft, soft)
            strict_name = display_by_key.get(strict, strict)
            if soft == strict:
                st.caption(f"Судья с финалами у этого танцора: {soft_name} "
                           f"(ср. нормир. место {norm_by_judge[soft]:.2f}).")
            else:
                st.caption(f"Самый мягкий судья этого танцора: {soft_name} "
                           f"(ср. нормир. место {norm_by_judge[soft]:.2f}); "
                           f"самый строгий: {strict_name} ({norm_by_judge[strict]:.2f}).")
        st.caption("Отборы — да/alt/нет судей PDF (в т.ч. synthetic-«нет» — "
                   "такие же «нет», решение 2026-12-29). Финалы — места судей "
                   "парам этого танцора; нормир. место = место / размер поля.")
        detail = view.copy()
        detail["Год"] = detail["event_id"].map(
            lambda e: meta.get(e, {}).get("year", "?"))
        detail["Мероприятие"] = detail["event_id"].map(
            lambda e: html.unescape(str(meta.get(e, {}).get("name", e))))
        detail["Раунд"] = detail["round_kind"].map(
            lambda k: _JUDGE_ROUND_LABELS.get(k, k))
        detail["Вердикт"] = detail["verdict_norm"].map(_judge_verdict_label)
        detail["Исход"] = detail["row_result_norm"].map(_judge_result_label)
        if "judge_key" in detail.columns:
            detail["Судья"] = [
                (str(n).strip() or _judge_key_label(str(k)))
                for n, k in zip(detail["judge_name"], detail["judge_key"])
            ]
            detail = detail.drop(columns=["judge_name", "judge_key"])
        else:
            detail["Судья"] = detail["judge_name"].map(
                lambda n: str(n).strip() or "—")
            detail = detail.drop(columns=["judge_name"])
        detail = detail.rename(columns={"contest_name": "Конкурс"})
        detail = detail[["Год", "Мероприятие", "Конкурс", "Раунд",
                         "Судья", "Вердикт", "Исход"]]
        detail = detail.sort_values(["Год", "Мероприятие", "Конкурс", "Судья"],
                                    kind="stable").reset_index(drop=True)
        st.dataframe(detail, width="stretch", hide_index=True, height=360)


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
    _judging_block(person, store)