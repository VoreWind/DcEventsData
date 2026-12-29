"""HTTP-клиент API danceconvention.net.

Запуск самостоятельно:
    python -m src.api_client --event-id 300926550 --slug 300926550-shooba-dooba-swing

Правила (AGENTS.md): задержка 1.5 с между запросами, 3 попытки с exponential
backoff, сырой ответ сохраняется в data/raw/<endpoint>/<id>.json, ошибки
403/429/нестандартный ответ прерывают выполнение.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import requests

from src import constants


class ApiError(RuntimeError):
    """Ошибка запроса или ответа API. Прерывает запуск, не глотается."""


_last_request_at: float | None = None


def _wait_slot() -> None:
    """Соблюдает минимальную задержку REQUEST_DELAY между запросами."""
    global _last_request_at
    now = time.monotonic()
    if _last_request_at is not None:
        wait = constants.REQUEST_DELAY - (now - _last_request_at)
        if wait > 0:
            time.sleep(wait)
    _last_request_at = time.monotonic()


def _request(method: str, url: str, referer: str | None = None,
             form_data: dict | None = None) -> dict | list:
    """Запрос с задержкой и ретраями; возвращает разобранный JSON. Бросает ApiError."""
    headers = dict(constants.HEADERS)
    if referer:
        headers["Referer"] = referer

    last_error: str | None = None
    for attempt in range(1, constants.MAX_RETRIES + 1):
        _wait_slot()
        try:
            if method == "POST":
                response = requests.post(url, headers=headers, data=form_data,
                                         timeout=constants.REQUEST_TIMEOUT)
            else:
                response = requests.get(url, headers=headers, timeout=constants.REQUEST_TIMEOUT)
        except requests.RequestException as exc:
            last_error = f"сетевая ошибка: {exc}"
        else:
            if response.status_code in (403, 429):
                raise ApiError(
                    f"HTTP {response.status_code} для {url} — прерываю запуск "
                    f"(возможно, устарели cookie/заголовки; см. API_NOTES.md)"
                )
            if response.status_code >= 500:
                last_error = f"HTTP {response.status_code}"
            else:
                try:
                    return response.json()
                except ValueError as exc:
                    raise ApiError(f"нестандартный ответ (не JSON) для {url}: {exc}") from exc
        if attempt < constants.MAX_RETRIES:
            delay = constants.BACKOFF_BASE * (2 ** (attempt - 1))
            print(f"[api_client] попытка {attempt} не удалась ({last_error}), "
                  f"повтор через {delay:.1f} с", file=sys.stderr)
            time.sleep(delay)

    raise ApiError(f"не удалось получить {url} за {constants.MAX_RETRIES} попыток: {last_error}")


def get_json(url: str, referer: str | None = None) -> dict | list:
    """GET-запрос, возвращающий JSON."""
    return _request("GET", url, referer=referer)


def get_binary(url: str, referer: str | None = None) -> bytes:
    """GET-запрос с той же задержкой/ретраями, что и JSON; возвращает байты.

    Для файлов (PDF раундов): не-200 и сетевые ошибки обрабатываются так же,
    как в _request (403/429 — прерывание, 5xx — повтор).
    """
    headers = dict(constants.HEADERS)
    if referer:
        headers["Referer"] = referer

    last_error: str | None = None
    for attempt in range(1, constants.MAX_RETRIES + 1):
        _wait_slot()
        try:
            response = requests.get(url, headers=headers,
                                    timeout=constants.REQUEST_TIMEOUT)
        except requests.RequestException as exc:
            last_error = f"сетевая ошибка: {exc}"
        else:
            if response.status_code in (403, 429):
                raise ApiError(
                    f"HTTP {response.status_code} для {url} — прерываю запуск "
                    f"(возможно, устарели cookie/заголовки; см. API_NOTES.md)"
                )
            if response.status_code >= 500:
                last_error = f"HTTP {response.status_code}"
            elif response.status_code == 200:
                return response.content
            else:
                last_error = f"HTTP {response.status_code}"
        if attempt < constants.MAX_RETRIES:
            delay = constants.BACKOFF_BASE * (2 ** (attempt - 1))
            print(f"[api_client] попытка {attempt} не удалась ({last_error}), "
                  f"повтор через {delay:.1f} с", file=sys.stderr)
            time.sleep(delay)

    raise ApiError(f"не удалось получить {url} за {constants.MAX_RETRIES} попыток: {last_error}")


def post_form_json(url: str, form_data: dict, referer: str | None = None) -> dict | list:
    """POST с form-urlencoded телом, возвращающий JSON."""
    return _request("POST", url, referer=referer, form_data=form_data)


def save_raw(endpoint: str, raw_id: str | int, data: object, force: bool = False) -> Path:
    """Сохраняет сырой ответ в data/raw/<endpoint>/<id>.json.

    Повторная запись только при force=True (AGENTS.md, правило 2).
    Возвращает путь; пропуск существующего файла тоже считается успехом.
    """
    path = constants.RAW_DIR / endpoint / f"{raw_id}.json"
    if path.exists() and not force:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    # Атомарная запись: во время обрыва в кэше не остаётся обрезанного JSON.
    tmp_path = path.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    tmp_path.replace(path)
    return path


def save_raw_bytes(endpoint: str, raw_id: str | int, data: bytes, suffix: str = ".pdf",
                   force: bool = False) -> Path:
    """Сохраняет бинарный сырой файл в data/raw/<endpoint>/<id><suffix>.

    Аналог save_raw для байтов (PDF раундов); атомарная запись .tmp → replace.
    Повторная запись только при force=True (AGENTS.md, правило 2).
    """
    path = constants.RAW_DIR / endpoint / f"{raw_id}{suffix}"
    if path.exists() and not force:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(suffix + ".tmp")
    with open(tmp_path, "wb") as fh:
        fh.write(data)
    tmp_path.replace(path)
    return path


def fetch_event_results(event_id: int, slug: str, force: bool = False) -> Path:
    """Скачивает результаты мероприятия и сохраняет сырой JSON.

    Уже скачанный кэш (без force) не перезапрашивается — AGENTS.md, правило 2:
    повторные скачивания только при --force.
    """
    cached = constants.RAW_DIR / constants.ENDPOINT_EVENT_RESULTS / f"{event_id}.json"
    if cached.exists() and not force:
        return cached
    url = (
        f"{constants.BASE_URL}/eventdirector/ru/eventpage/"
        f"results:renderData?t:ac={slug}"
    )
    referer = f"{constants.BASE_URL}/eventdirector/ru/eventpage/{slug}"
    data = get_json(url, referer=referer)
    return save_raw(constants.ENDPOINT_EVENT_RESULTS, event_id, data, force=force)


def main() -> int:
    parser = argparse.ArgumentParser(description="Скачать результаты мероприятия (итерация 1)")
    parser.add_argument("--event-id", type=int, required=True, help="числовой eventId мероприятия")
    parser.add_argument("--slug", required=True,
                        help="slug из eventPage, например 300926550-shooba-dooba-swing")
    parser.add_argument("--force", action="store_true", help="перезаписать уже сохранённый файл")
    args = parser.parse_args()

    try:
        path = fetch_event_results(args.event_id, args.slug, force=args.force)
    except ApiError as exc:
        print(f"ОШИБКА: {exc}", file=sys.stderr)
        return 1

    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or "pages" not in data:
        print(f"ОШИБКА: сохранённый JSON не похож на ответ results:renderData ({path})",
              file=sys.stderr)
        return 1
    print(f"Сохранено: {path} ({path.stat().st_size} байт, валидный JSON)")
    return 0


if __name__ == "__main__":
    sys.exit(main())