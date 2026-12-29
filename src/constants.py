"""Конфигурация проекта. Единственное место для всех констант."""
from pathlib import Path

BASE_URL = "https://danceconvention.net"

# Сеть: задержка между запросами и политика ретраев (см. AGENTS.md, правила 3-4).
REQUEST_DELAY = 1.5  # сек между запросами
MAX_RETRIES = 3      # всего попыток на запрос
BACKOFF_BASE = 1.5   # exponential backoff: 1.5, 3.0, ...

# Каталоги данных: абсолютные от корня проекта (src/constants.py → parents[1]),
# а не относительные от CWD — иначе приложение падает при запуске из другого
# каталога (Streamlit Cloud: рабочий каталог не совпадает с корнем репозитория).
BASE_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = BASE_DIR / "data"
RAW_DIR = DATA_DIR / "raw"
PROCESSED_DIR = DATA_DIR / "processed"

# Нас интересуют только мероприятия с этим тегом в affiliations.
AFFILIATION_FILTER = "WSDC"

# Выборка анализа: только мероприятия этой страны (ISO alpha-2) — решение
# пользователя 2026-12-28: иностранные ивенты исключены из отчётов, серий,
# визуализации и массового сбора ЦЕЛИКОМ. Сырые ответы годов и events.csv
# остаются полными (фильтрация — на уровне processed-данных и загрузки).
EVENT_COUNTRY = "RU"

# Канонизация имён (итерация 5). Порядок: trim → сжатие пробелов → lower →
# ё→е → удаление апострофов и модификаторов (Gulʹnara == Gulnara).
# Транслит и склейка дублей — только через data/needs_review.csv, вручную.
APOSTROPHE_CHARS = "ʼʹ´'`‘’"

# Таблица транслита кириллицы — только для генерации needs_review,
# автоматически имена НЕ объединяет.
TRANSLIT_RU = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "x", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}

# Пороги поиска похожих имён для needs_review: равная фамилия, разница в
# именах не больше MAX_NAME_DISTANCE, каждая часть имени не короче
# MIN_NAME_PART_LEN (иначе short-имена вроде "en lee"/"ian lee" шумят).
MAX_NAME_DISTANCE = 2
MIN_NAME_PART_LEN = 3

# Матчинг PDF↔CSV (src/pdf_match.py, итерация 15): кросс-скриптовые пары
# (кириллица PDF ↔ латиница CSV и наоборот) допускают разницу до
# CROSS_SCRIPT_FUZZY_MAX, но ТОЛЬКО в контексте пары: вторая сторона пары
# должна совпасть точно/транслитом в той же строке CSV (иначе «+1/+2»
# поднимали ambiguous с 18% до 79% — опыт 2026-12-28). Причина: механический
# TRANSLIT_RU расходится с частыми латинскими написаниями («Семён» →
# «semen» vs «Semion», lev=2-3). Все такие совпадения — degree=fuzzy,
# т.е. попадают в needs_review_pdfs.csv, автосклейки нет.
CROSS_SCRIPT_FUZZY_MAX = 4

# Персональный профиль участника (src/profile.py).
PROFILE_TOP_RESULTS = 12    # строк в таблице «Лучшие результаты»
PROFILE_TOP_PARTNERS = 10   # партнёров перечисляем поимённо в разделе «Партнёры»

# Ключевые слова в названии конкурса → уровень (порядок важен: ProAm раньше).
CONTEST_LEVELS = (
    ("ProAm", ("proam", "pro/am", "pro(f)am", "pro am")),
    ("Sophisticated", ("sophisticat",)),
    ("Intermediate", ("intermediate",)),
    ("Novice", ("novice", "newcomer")),
)

# Рейтинговые номинации (решение пользователя 2026-12-29, итерация 19 PLAN.md):
# Jack&Jill {Newcomer, Novice, Intermediate, Advanced, All Star} и написания —
# канонические строки contest_map.csv (порядок слов РАЗНЫЙ — legacy канонизации,
# не нормализовать!). Newcomer ≡ Novice уже слит детерминированно (алиас
# newcomer→novice, итерация 9); «Advanced All Star» добавлен по решению
# пользователя («WSDC Advanced/All-Star», MDC 2016). Фильтр «только
# рейтинговые» карточки судейства (judge_verdicts_viz.contest_canonical).
RATING_JNJ_CANONICAL = frozenset({
    "Jack & Jill Novice",
    "Intermediate Jack & Jill",
    "Advanced Jack & Jill",
    "All Star Jack & Jill",
    "Advanced All Star",
})

# Определение страны мероприятия по тексту location (src/enrich_events.py).
# COUNTRY_TOKENS — сопоставление подстрокой (нижний регистр, после html.unescape).
# COUNTRY_BOUNDARY_TOKENS — только на границах слова (короткие/однозначно опасные:
# штаты США, ISO-коды, омонимы: «utah»⊂«Ōtautahi», «gent»⊂«agent», «or» — английское слово).
COUNTRY_TOKENS = {
    "RU": ["россия", "russia", "москв", "москов", "moscow", "петербург", "petersburg",
           "самар", "казан", "kazan", "екатеринбург", "нижний новгород", "nizhny",
           "ростов-на-дон", "ростов", "воронеж", "сочи", "sochi", "краснодар", "тюмен",
           "перм", "владивосток", "калининград", "ярослав", "саратов", "ульяновск",
           "ижевск", "красноярск", "омск", "тул"],
    "UA": ["украина", "ukraine", "киев", "kiev", "kyiv", "харьков", "одесса"],
    "AU": ["австралия", "australia", "sydney", "melbourne", "perth", "gold coast",
           "adelaide", "brisbane", "canberra", "hunter valley", "new south wales"],
    "NZ": ["новая зеландия", "new zealand", "auckland", "wellington", "christchurch"],
    "US": ["сша", "usa", "united states", "new york", "california", "calif", "texas",
           "florida", "los angeles", "san francisco", "chicago", "boston", "seattle",
           "denver", "orlando", "miami", "san diego", "del mar", "redwood city",
           "irvine", "ann arbor", "new jersey", "washington", "dallas", "houston",
           "austin", "philadelphia", "las vegas", "portland", "minneapolis",
           "sacramento", "burlingame", "san rafael", "cincinnati", "ohio",
           "brooklyn park", "minnesota", "salt lake city"],
    "GB": ["великобрита", "united kingdom", "great britain", "london", "manchester",
           "birmingham", "edinburgh"],
    "FR": ["франция", "france", "paris", "lyon", "marsel", "marseille"],
    "DE": ["германия", "germany", "berlin", "hamburg", "munich", "münchen", "munchen",
           "köln", "cologne", "frankfurt", "stuttgart", "leipzig"],
    "NL": ["нидерланд", "netherlands", "amsterdam", "rotterdam", "utrecht", "den haag"],
    "SE": ["швеция", "sweden", "stockholm", "gothenburg", "göteborg", "goteborg", "malmo"],
    "NO": ["норвегия", "norway", "oslo", "trondheim", "bergen", "stavanger"],
    "DK": ["дания", "denmark", "copenhagen"],
    "FI": ["финляндия", "finland", "helsinki", "espoo"],
    "PL": ["польша", "poland", "warsaw", "warszawa", "krakow", "kraków", "cracow",
           "wroclaw", "wrocław", "poznań", "poznan", "gdansk", "gdańsk"],
    "CZ": ["чехия", "czech", "prague", "praha", "brno"],
    "AT": ["австрия", "austria", "vienna", "wien", "salzburg"],
    "CH": ["швейцария", "switzerland", "zurich", "zürich", "geneva", "genève", "basel"],
    "IT": ["италия", "italy", "milan", "milano", "roma", "florence", "firenze",
           "venice", "venezia", "turin"],
    "ES": ["испания", "spain", "madrid", "barcelona", "sanxenxo", "galicia", "галисия",
           "sevilla", "seville", "valencia", "mallorca"],
    "PT": ["португалия", "portugal", "lisbon", "lisboa", "porto"],
    "HU": ["венгрия", "hungary", "budapest"],
    "LV": ["латвия", "latvia", "riga", "рыга"],
    "LT": ["литва", "lithuania", "vilnius", "vilna", "kaunas", "klaipeda"],
    "EE": ["эстония", "estonia", "tartu", "tallinn", "таллинн"],
    "GE": ["грузия", "georgia", "tbilisi", "тбилиси", "batumi", "kutaisi"],
    "AM": ["армения", "armenia", "yerevan", "ереван", "gyumri"],
    "AZ": ["азербайджан", "azerbaijan", "baku", "баку"],
    "KZ": ["казахстан", "kazakhstan", "almaty", "astana", "караганда"],
    "BY": ["беларусь", "belarus", "minsk", "могилев", "гомель", "брест", "grodno"],
    "IL": ["израиль", "israel", "tel aviv", "tel-aviv", "jerusalem", "йерушалаим",
           "эйлат", "eilat", "haifa", "herzliya"],
    "TR": ["турция", "turkey", "istanbul", "antalya"],
    "KR": ["корея", "korea", "seoul", "busan", "incheon"],
    "JP": ["япония", "japan", "tokyo", "osaka", "fukuoka"],
    "CN": ["китай", "china", "beijing", "shanghai", "shenzhen"],
    "SG": ["сингапур", "singapore"],
    "TH": ["таиланд", "thailand", "bangkok", "phuket"],
    "MY": ["малайзия", "malaysia", "kuala lumpur", "penang"],
    "BR": ["бразилия", "brazil", "fortaleza", "são paulo", "sao paulo", "rio de janeiro"],
    "CA": ["канада", "canada", "toronto", "vancouver", "montreal", "ottawa"],
    "MX": ["мексика", "mexico"],
    "AR": ["аргентина", "argentina", "buenos aires"],
    "GR": ["греция", "greece", "athens", "thessaloniki"],
    "HR": ["хорватия", "croatia", "zagreb", "rovinj"],
    "SI": ["словения", "slovenia", "ljubljana"],
    "RS": ["сербия", "serbia", "belgrade", "beograd"],
    "BG": ["болгария", "bulgaria", "sofia"],
    "RO": ["румыния", "romania", "bucharest", "cluj"],
    "BE": ["бельгия", "belgium", "brussels", "brussel", "antwerp"],
    "IE": ["ирландия", "ireland", "dublin", "galway"],
    "IS": ["исландия", "iceland", "reykjavik"],
    "GY": ["guyana", "гейана"],
}
COUNTRY_BOUNDARY_TOKENS = {
    "US": ["ca", "tx", "ny", "fl", "il", "ma", "wa", "mn", "oh", "az", "nv", "mi",
           "pa", "va", "md", "ga", "nc", "sc", "tn", "utah"],
    "NZ": ["nz"],
    "RU": ["спб", "уфа", "ufa"],
    "BE": ["gent"],
    "HR": ["split"],
}

# Ручные решения по странам событий, где location неоднозначен или пуст
# (уточнены у пользователя 2026-12-22). Ключ — eventId строкой.
EVENT_COUNTRY_OVERRIDES = {
    "638251": "AU",     # Swing Escape 2017, «Shoal Bay» — серия Swing Escape шла в Австралии
    "8421430": "RU",    # Americano Dance Camp 2024, «Парк-отель Дубрава» — лагерь в Самарской обл.
    "300139570": "RU",  # Americano Dance Camp 2025, то же
}

# Нормализация городов для экранов визуализации (viz/filters.normalize_city).
# Ключ — casefold-строка ПОСЛЕ обрезки «до первой запятой» и префикса «г.»;
# значение — отображаемое имя. Только языковые варианты одного города
# (полная нормализация не делается — VIZ_SPEC.md, V-итерация 2).
CITY_ALIASES = {
    "moscow": "Москва",
    "saint petersburg": "Санкт-Петербург",
    "st. petersburg": "Санкт-Петербург",
    "st petersburg": "Санкт-Петербург",
    "spb": "Санкт-Петербург",
    "sankt-peterburg": "Санкт-Петербург",
    "ufa": "Уфа",
    "kazan": "Казань",
    "samara": "Самара",
    "ekaterinburg": "Екатеринбург",
    "nizhny novgorod": "Нижний Новгород",
    "novosibirsk": "Новосибирск",
    "rostov-na-donu": "Ростов-на-Дону",
    "rostov-on-don": "Ростов-на-Дону",
    "sochi": "Сочи",
    "balashikha": "Балашиха",
    "krasnodar": "Краснодар",
    "perm": "Пермь",
    "voronezh": "Воронеж",
    "kaliningrad": "Калининград",
    "vladivostok": "Владивосток",
    "tolyatti": "Тольятти",
    "slc": "Salt Lake City",
}

# Кандидаты на объединение городов (src/city_normalize.py): административные
# префиксы, снимаемые перед сравнением; короткий хвост префикса/аббревиатуры
# (CITY_PREFIX_MIN_LEN) считается кандидатом только при длине длинного ≥ 6.
CITY_ADMIN_PREFIXES = ("посёлок", "поселок", "город", "г.", "деревня", "с.", "пгт", "мыз")
CITY_PREFIX_MIN_LEN = 4

# Группировка выпусков мероприятий в серии/франшизы (src/event_groups.py,
# VIZ_SPEC V-итерация 5). Пороги — по результатам аудита от 2026-12-22.
EVENT_FUZZY_THRESHOLD = 0.85   # автообъединение — только пары одной страны
EVENT_REVIEW_FLOOR = 0.60      # нижняя граница review-кандидатов одной страны
EVENT_REVIEW_TRANSLIT = 0.70   # порог транслита для пар кириллица↔латиница

# Рекомендации к review-парам из разбора аудита 2026-12-22.
# Ключ — отсортированная пара нормализованных базовых имён; значение —
# рекомендация (same/different/?); решение принимает человек в файле
# data/needs_review_events.csv (колонка decision). "?" — честно спорно.
EVENT_REVIEW_RECOMMENDATIONS = {
    # — серия «Шуба Дуба» (пример пользователя, все Москва) —
    ("shooba dooba swing", "шуба дуба свинг"): "same",
    ("shooba dooba swing", "shooba dooba swing без пяти минут"): "same",
    # — московская семья Westie (аудит: переименование + gala-формат) —
    ("moscow westie fest", "westie fest"): "same",
    ("moscow westie fest", "moscow westie fest gala edition"): "same",
    # — Уфа, Honey Fest (pre-WSDC — разминка того же феста) —
    ("honey fest", "honey fest pre wsdc"): "same",
    # — переименования/суффиксы того же ивента —
    ("new zealand open swing dance championships",
     "the nz open swing dance championships"): "same",
    ("tlv swingfest", "tlv swingfest wsdc"): "same",
    ("riga summer swing", "riga summer swing cancelled"): "same",
    ("korea westival", "korea westival _ th anniversary"): "same",
    ("odyssey west coast swing",
     "odyssey west coast swing gold coast australia"): "same",
    ("go west swingfest", "go west swingfest go west bachatafest"): "same",
    # — разные ивенты (разные страны/бренды) —
    ("korean open wcs championships", "russian open wcs championship"): "different",
    ("arousa westie fest", "paris westie fest"): "different",
    ("odyssey west coast swing", "simply adelaide west coast swing"): "different",
    ("kazan el fest", "sea dance fest"): "different",
    ("go west swingfest", "westeroz swing"): "different",
    ("swingsation", "swingtimate"): "different",
    ("honey fest", "kazan el fest"): "different",
    ("swing escape", "swingsation"): "different",
    # — честно спорное: NZ, разные города, у обоих нет результатов —
    ("new year s summer swing camp", "summer swing camp"): "?",
    # — NZ-серия: организатор добавил WCS в название с 2024 —
    ("the nz open", "the nz wcs open"): "same",
}

# Ручные подсказки: пары одной серии, которые не ловятся ни одним порогом
# (ключ — отсортированная пара базовых имён; значение — рекомендация).
# Попадают в review-файл с reason=manual_hint; решение всё равно за человеком.
EVENT_REVIEW_MANUAL_HINTS = {
    # непрерывность 2019→2020, одна NZ, сокращение названия:
    # «The NZ Open Swing Dance Championships» → «The NZ Open»
    ("the nz open", "the nz open swing dance championships"): "same",
}

# Нормализация названий конкурсов (итерация 9). Цель: JnJ/Jack'n'Jill/Jack and
# Jill/J&J → одна категория с сохранением уровня (Advanced/Intermediate/... —
# разные категории). Канонический вид отображаемого имени: «Jack & Jill».
CONTEST_JNJ_DISPLAY = "Jack & Jill"

# Токены, удаляемые без следа (связки, шум, аннотации раунда).
# "wsdc" безопасно: аудит 2026-12-23 — 0 случаев, когда (X, WSDC X) встречались
# на одном событии одновременно; "0" — шум («JnJ ProAm newcomer / novice 0»).
CONTEST_DROP_TOKENS = {"and", "n", "for", "division", "final", "finals", "wsdc", "0"}

# Словоформы/опечатки/аббревиатуры → канонический токен.
CONTEST_TOKEN_ALIASES = {
    "advance": "advanced",          # опечатка «Advance Jack & Jill»
    "sophistcated": "sophisticated",  # опечатка «Sophistcated Jack & Jill»
    "int": "intermediate",          # «J&J Int»
    "adv": "advanced",              # «Blind Jack'n'Jill (Adv/AS)»
    "newcomer": "novice", "newcomers": "novice", "novices": "novice",
    "champ": "champion", "champions": "champion",
    "allstars": "allstar", "allstar": "allstar",
    "master": "masters",
    "levels": "level",
    "proam": "pro am",
}
# «as» → allstar только если в том же имени есть «adv» («Adv/AS»),
# иначе «as» — английское слово. См. _contest_tokens.
CONTEST_CONDITIONAL_ALIASES = {"as": ("advanced", "allstar")}

# Содержимое […] (без пунктуации, lower), удаляемое как аннотация раунда.
# ОСТОРОЖНО: [F]/[L] у «ProAm Strictly …» СОСУЩЕСТВУЮТ на одном событии —
# это разные дивизионы, их трогать нельзя (аудит 2026-12-23).
CONTEST_BRACKET_NOISE = {"final", "finals"}

# Отображение токенов в display-имя (иначе — token.capitalize()).
CONTEST_DISPLAY_OVERRIDES = {"wcs": "WCS", "zouk": "Zouk", "pro": "Pro", "am": "Am",
                             "jackpot": "JackPot"}

# «Голые» уровни конкурсов — это уровни Jack & Jill: на событии параллельно идут
# Strictly/Routines с яльными названиями, поэтому «Novice», «Intermediate»,
# «Advanced», «All Star» — те же категории, что и «… Jack & Jill …» (иначе в
# одном событии и в heatmap серии две категории одного уровня).
# Ключ — contest_key голого уровня, значение — contest_key его JnJ-кластера;
# каноническое имя берётся у этого кластера (единый источник, без хардкода
# отображаемых имён). Действует на весь ключ, поэтому «Newcomer» (алиас
# newcomer→novice, итерация 9) и «WSDC Novice» попадают туда же.
# Решение пользователя 2026-12-23: novice, intermediate, advanced, allstar.
CONTEST_BARE_LEVEL_TO_JNJ = {
    "novice": "jnj novice",
    "intermediate": "intermediate jnj",
    "advanced": "advanced jnj",
    "allstar": "allstar jnj",
}

# Порядок уровней в display-имени (низший → высший).
CONTEST_LEVEL_ORDER = ("novice", "intermediate", "sophisticated",
                       "advanced", "allstar", "champion")

# Порог нечёткого сравнения display-имён для review-пар (итерация 9).
CONTEST_REVIEW_FLOOR = 0.80

# Рекомендации к review-парам (ключ — отсортированная пара канонических ключей).
# "?" — честно спорно, решение за человеком.
CONTEST_REVIEW_RECOMMENDATIONS = {
    ("a all australian j", "all annie australian jack"): "?",
    ("all da gatchi jnj level", "all dagachi jnj level"): "same",
    ("advanced all jnj", "advanced allstar jnj"): "same",
    ("advanced intermediate jnj", "advanced intermediate jnj open"): "same",
    ("dress jackpot jill up", "dress jackpot up"): "?",
    ("jackpot", "jackpot jill"): "?",
}

# Ручные подсказки: пары, которые не ловятся нечётким порогом (ключ —
# отсортированная пара канонических ключей). Решения — через review-файл.
CONTEST_REVIEW_MANUAL_HINTS = {
    ("a all australian j", "all annie australian jack"):
        "J&A — вероятно женский аналог JnJ на том же событии (All Australian)",
    ("all da gatchi jnj level", "all dagachi jnj level"):
        "написание бренда DaGaChi в двух вариантах",
    ("advanced all jnj", "advanced allstar jnj"):
        "«Advanced/All-JNJ» — «All» без «Star» = All Star",
    ("advanced intermediate jnj", "advanced intermediate jnj open"):
        "«Open JnJ (Intermediate + Advanced)» = та же комбинация уровней",
    ("dress jackpot jill up", "dress jackpot up"):
        "бренд JackPot: с хвостом Jill и без",
    ("jackpot", "jackpot jill"):
        "бренд JackPot: «JackPot» и «JackPot & Jill» — один конкурс?",
}

# Имена эндпоинтов — подкаталоги в data/raw.
ENDPOINT_EVENTS_ARCHIVE = "eventsarchive_loadyear"
ENDPOINT_EVENT_RESULTS = "eventpage_results"
ENDPOINT_ROUNDSCORES = "roundscores"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:157.0) "
        "Gecko/20100101 Firefox/157.0"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": BASE_URL + "/",
    "X-Dcnet-Lang": "ru",
    "X-Requested-With": "XMLHttpRequest",
}

REQUEST_TIMEOUT = 30  # сек на один запрос