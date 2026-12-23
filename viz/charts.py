"""Фабрики графиков Plotly (VIZ_SPEC.md) — переиспользуются экранами."""
from __future__ import annotations

from collections import Counter

import pandas as pd
import plotly.express as px

UNKNOWN_LABEL = "Неизвестно"
OTHERS_LABEL = "Прочие"


def events_per_year_chart(df: pd.DataFrame):
    """Столбчатая диаграмма количества мероприятий по годам; пусто → None."""
    if df.empty:
        return None
    counts = df.groupby("year").size().rename("events").reset_index()
    fig = px.bar(counts, x="year", y="events",
                 labels={"year": "Год", "events": "Мероприятий, шт"},
                 title="Количество мероприятий по годам")
    fig.update_xaxes(dtick=1)
    fig.update_traces(hovertemplate="Год: %{x}<br>Мероприятий: %{y} шт<extra></extra>")
    return fig


def _horizontal_bar(counts: list[tuple[str, int]], title: str):
    """Горизонтальные бары; список сортируется по убыванию, на графике largest сверху."""
    if not counts:
        return None
    ordered = sorted(counts, key=lambda x: x[1])  # по возрастанию: последний — сверху
    fig = px.bar(x=[n for _, n in ordered], y=[c for c, _ in ordered],
                 orientation="h", labels={"x": "Человек", "y": ""}, title=title)
    fig.update_layout(yaxis_title=None, margin=dict(l=10, r=10, t=40, b=10))
    fig.update_traces(hovertemplate="%{y}: %{x} чел.<extra></extra>")
    return fig


def city_top10_chart(city_counts: dict[str, int], top_n: int = 10):
    """Города → число людей: top-N + «Прочие»; ключ "" → «Неизвестно» (если есть).

    Сумма всех сегментов = общее число участников (критерий VIZ_SPEC, V-итерация 2).
    """
    items = sorted(((c, n) for c, n in city_counts.items() if c), key=lambda x: -x[1])
    counts = list(items[:top_n])
    rest = sum(n for _, n in items[top_n:])
    if rest:
        counts.append((OTHERS_LABEL, rest))
    unknown = city_counts.get("", 0)
    if unknown:
        counts.append((UNKNOWN_LABEL, unknown))
    return _horizontal_bar(counts, f"Участники по городам (top-{top_n} + прочие)")


def country_chart(country_counts: dict[str, int]):
    """Страны → число людей, сортировка по убыванию; "" → «Неизвестно»."""
    counts = sorted(((c, n) for c, n in country_counts.items() if c), key=lambda x: -x[1])
    unknown = country_counts.get("", 0)
    if unknown:
        counts.append((UNKNOWN_LABEL, unknown))
    return _horizontal_bar(counts, "Участники по странам")


def rank_distribution_chart(counts: dict[str, int]):
    """Распределение мест участника (VIZ_SPEC, V-итерация 3).

    Пять баров строго по спецификации: 1-е / 2-е / 3-е / финалы / участие.
    Нули показываем («показать что есть, без выдумывания категорий»).
    """
    order = ["1-е", "2-е", "3-е", "Финалы", "Участие"]
    counts = [(label, int(counts.get(label, 0))) for label in order]
    return _horizontal_bar(counts, "Распределение мест")


def participants_line_chart(points: list[dict]):
    """Линейный график уникальных участников по выпускам серии (V-итерация 5).

    points: [{"date": ISO-дата, "label": имя выпуска, "participants": int}],
    хронологически; x = дата начала (выпуски в один год не накладываются).
    """
    if not points:
        return None
    df = pd.DataFrame(points)
    fig = px.line(df, x="date", y="participants", markers=True,
                  labels={"date": "Выпуск (дата начала)", "participants": "Уникальных участников"},
                  title="Уникальные участники по выпускам")
    fig.update_traces(customdata=df["label"],
                      hovertemplate="Выпуск: %{customdata}<br>Дата: %{x|%d.%m.%Y}"
                                    "<br>Участников: %{y}<extra></extra>")
    return fig


def stacked_share_chart(items: list[dict], title: str, top_n: int):
    """Stacked-бар по выпускам: категории top-N (по суммарному числу) + «Прочие».

    items: [{"date", "label", "cat", "n"}] — численности категорий по выпускам.
    """
    if not items:
        return None
    totals: Counter = Counter()
    for it in items:
        totals[it["cat"]] += it["n"]
    top = [c for c, _ in totals.most_common(top_n)]
    order = top + ([OTHERS_LABEL] if len(totals) > top_n else [])
    df = pd.DataFrame(items)
    df["cat"] = df["cat"].where(df["cat"].isin(set(top)), OTHERS_LABEL)
    df["cat"] = pd.Categorical(df["cat"], categories=order, ordered=True)
    agg = df.groupby(["date", "label", "cat"], as_index=False, observed=True)["n"].sum()
    fig = px.bar(agg, x="date", y="n", color="cat",
                 labels={"date": "Выпуск (дата начала)", "n": "Человек", "cat": ""},
                 title=title)
    fig.update_layout(barmode="stack", legend_title_text="",
                      legend=dict(orientation="h", yanchor="bottom", y=-0.25))
    fig.update_traces(hovertemplate="%{fullData.name}: %{y} чел.<extra></extra>")
    return fig


def category_heatmap(matrix: pd.DataFrame,
                     title: str = "Год × категория (уникальные участники)"):
    """Heatmap «выпуски × категории» (V-итерация 5).

    Строки — конкурсы (по убыванию суммарного числа), столбцы — выпуски
    (хронологически); нули остаются пустыми (нет участников / нет результатов).
    """
    if matrix.empty:
        return None
    matrix = matrix.loc[matrix.sum(axis=1).sort_values(ascending=False).index]
    masked = matrix.mask(matrix <= 0)
    fig = px.imshow(masked, text_auto=True, aspect="auto",
                    labels=dict(x="Выпуск (дата начала)", y="Категория", color="Участников"),
                    title=title, color_continuous_scale="Blues")
    fig.update_layout(coloraxis_colorbar=dict(title="Чел."))
    return fig