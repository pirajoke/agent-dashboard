"""Одна очистка для всего, что «Спросить» отправляет модели (ревью #367): сводка вкладок, текст открытой страницы,
проекция «Архитектура», прошлые реплики и сам вопрос.

Первая линия — сами источники: сводка строится из выбранных полей каждой вкладки (assistant_digest.py), а вкладка
SIM-карт вообще не даёт текста страницы. Эта очистка — вторая линия: всё, что похоже на ключ, токен, пароль, заголовок
авторизации, ссылку, почту, путь к файлу, телефон, id чата или длинный номер (ICCID, IMSI, карта), заменяется меткой.
Даты, время и суммы вида «1 234 567 ₽» (с валютой рядом) остаются: на них держится ответ.
"""
from __future__ import annotations

import re

HIDDEN = "[скрыто]"
NUMBER = "[номер]"

_SEP = r"[ \t   ]"  # пробел, таб, неразрывный, тонкий, узкий неразрывный
# Ключи и токены по виду.
_TOKENS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.IGNORECASE | re.DOTALL),
    re.compile(r"\b(?:sk-ant-|sk-proj-|sk-|rk-|pk_live_|sk_live_|gh[pousr]_|github_pat_|glpat-|xox[abeprs]-|xapp-|hf_|"
               r"AIza|ya29\.|npm_|pypi-|shpat_|dop_v1_)[A-Za-z0-9_.\-]{8,}"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{12,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*"),  # JWT
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{20,}"),  # токен Telegram-бота
]
# «Authorization: Bearer …», «Proxy-Authorization: Basic …», «Cookie: …» — вся строка после имени.
# Имя в кавычках тоже (ревью #367, круг 6): «"Cookie": "…"» в JSON.
_AUTH_HEADER = re.compile(r"\b((?:proxy-)?authorization|cookie|set-cookie|x-api-key|x-auth-token)\b[\"'»”]?\s*[:=]\s*[^\n]*",
                          re.IGNORECASE)
_AUTH_SCHEME = re.compile(r"\b(bearer|basic|digest|token)\b(\s+)[A-Za-z0-9._~+/=\-]{6,}", re.IGNORECASE)
# «token=…», «api_key: …», «"password": "…"», «пароль — …»: имя остаётся, значения нет целиком (ревью #367, круг 2):
# значение в кавычках — до закрывающей кавычки, со всеми пробелами; без кавычек — до конца строки или «,;».
_KEY_VALUE = re.compile(
    # Имя поля берётся целиком один раз (атомарно), признак секрета проверяется заглядыванием вперёд (ревью #367,
    # круг 10): раньше перебор мест слова внутри длинного имени был квадратичным.
    r"(?<![\w-])(?P<key>(?=[\w-]*?(?:api[_-]?key|apikey|access[_-]?key|secret|token|passw(?:or)?d|passwd|pwd|passphrase|"
    r"credential|private[_-]?key|key|session[_-]?id|auth[_-]?code|pin[_-]?code))(?>[\w-]+)|пароль|пин-код|секрет|"
    r"токен|ключ|код доступа|код входа|код подтверждения|одноразовый код|код из смс|смс-код|"
    r"passcode|access[_ -]?code|login[_ -]?code|"
    # Короткие коды (ревью #367, круг 6): «PIN: 1234», «OTP code = 123456», «пин: …», «код из смс: …».
    r"(?:pin|otp|totp|mfa|2fa|cvv2?|cvc)(?:[_ -]?code|[_-][\w-]*)?|пин|одноразовый код|код подтверждения|"
    r"код из смс|смс-код|sms[_ -]?code|verification[_ -]?code|one[_ -]?time[_ -]?(?:code|password))"
    r"(?P<sep>[\"'»”]?(?:[ \t]*(?:=>|:|=)[ \t]*|[ \t]+[—-][ \t]+))"  # тире — только с пробелами: «key-029» не пара
    # Значение в кавычках — до настоящей закрывающей кавычки: «\"» и «\\» внутри его не заканчивают (ревью #367, круг 3).
    # Перевод строки значение не заканчивает (ревью #367, круг 4): в кавычках — до закрывающей кавычки или до конца
    # входного блока (круг 5: без предела длины — хвост длинного секрета не уходит модели; шаблон линейный),
    # без кавычек — до конца строки и всех следующих строк с отступом (продолжение многострочного значения).
    r"(?P<value>\"(?:\\[\s\S]|[^\"\\])*\"?|'(?:\\[\s\S]|[^'\\])*'?|«(?:\\[\s\S]|[^»\\])*»?"
    r"|“(?:\\[\s\S]|[^”\\])*”?"
    # Массив («"tokens": ["…", "…"]», круг 7): до закрывающей скобки, строки в кавычках — целиком.
    r"|\[(?:\"(?:\\[\s\S]|[^\"\\])*\"?|'(?:\\[\s\S]|[^'\\])*'?|[^\]\"'])*\]?"
    r"|[^\s\"'«“\[,;][^\n,;]*(?:\n[ \t]+[^\n]*)*)",
    re.IGNORECASE)
# «PIN 1234», «код подтверждения 482913» без двоеточия: цифры после такой метки — код, а не число из отчёта.
_SHORT_CODE = re.compile(r"(?<![\w-])(?P<key>(?:pin|otp|totp|2fa|mfa|cvv2?|cvc|пин|пин-код|смс-код)(?:[ _-]?(?:code|код))?"
                         r"|код из смс|код подтверждения|одноразовый код|код доступа|код входа|код|пароль|"
                         r"verification code|sms code|access code|passcode|password)"
                         r"(?P<sep>(?>[ \t]*)(?:(?:[#№:=]|[—-](?=[ \t]))(?>[ \t]*))?)\d{3,8}\b", re.IGNORECASE)  # «Код входа: 734192» (круг 8)
# Код перед меткой (круг 9): «734192 — ваш код подтверждения», «482913 is your verification code»,
# «G-734192 — код Google», «Ваш код: 1234» уже выше. Цифры, после которых в той же фразе (до 40 знаков) идёт «код/code/
# пароль/PIN/OTP», — код. Сумма с валютой рядом («1500 ₽») не трогается.
_CODE_BEFORE = re.compile(r"(?<![\d.,:/\w-])(?:[A-Z]-)?\d{4,8}(?![\d.,:/-]?\d)(?![ \t]?(?:[₽€$£¥]|руб|RUB|EUR|USD))"
                          r"(?=[^\n.!?]{0,40}?(?<![\w-])(?:код\w*|code|парол\w*|password|passcode|pin|otp)(?![\w]))",
                          re.IGNORECASE)
_HEX = re.compile(r"\b[A-Fa-f0-9]{24,}\b")
# Начало — только в начале серии знаков (круг 6): иначе «-----…» без цифр проверялся бы с каждой позиции.
_LONG_TOKEN = re.compile(r"(?<![\w/\-+=])(?=[A-Za-z0-9_\-+/=]*\d)(?=[A-Za-z0-9_\-+/=]*[A-Za-z])[A-Za-z0-9_\-+/=]{32,}")
_URL = re.compile(r"\b(?:[a-z][a-z0-9+.-]{1,15}://|www\.)[^\s<>\"'»)\]]+", re.IGNORECASE)
# Ссылка без схемы (круг 7): «example.com/a», «t.me/x» — домен с буквенной зоной и «/» после него.
# С портом тоже (круг 8): «example.test:8443/status», «localhost:7777», «127.0.0.1:7777/?tab=x», «10.0.0.5».
_BARE_URL = re.compile(r"(?<![\w@./:-])(?:(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}|localhost|\d{1,3}(?:\.\d{1,3}){3})"
                       r"(?::\d{2,5}(?!\d)(?:/[^\s<>\"'»)\]]*)?|/[^\s<>\"'»)\]]*)"
                       r"|(?<![\w@./:-])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
# Пароль во фразе без двоеточия (круг 7): «пароль от wifi qwerty123», «password is hunter2» — следующее слово скрыто.
_PASSWORD_WORD = re.compile(r"(?<![\w-])(?P<key>пароль|password|passwd|passcode|pwd)"
                            # атомарно: уже скрытое значение не толкает маску на соседнее слово (повтор не меняет текст)
                            r"(?P<sep>(?>(?:[ \t]+(?:от|для|к|for|to|of)[ \t]+[^\s:=]+)?)(?>[ \t]+(?:(?:—|-|это|is)[ \t]+)?))"
                            r"(?![\[])\S+", re.IGNORECASE)
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PATH = re.compile(
    r"(?:(?<![\w.:/\\])(?:~|\$HOME|\$\{HOME\}|\.{1,2})?/[^\s/,;)\]»\"'<>|]+(?:/[^\s/,;)\]»\"'<>|]*)+"
    r"|(?<![\w/.])(?:~|\.{1,2})/[^\s,;)\]»\"'<>|]+"  # «~/x», «./Makefile», «../x» — и один сегмент (круг 7)
    # Один сегмент от корня (круг 7): «/.dockerenv», «/app.env», «/etc», «/Users»; команды вроде «/grill» остаются.
    r"|(?<![\w.:/\\])/(?:\.[\w.-]+|[\w-]+\.[A-Za-z][\w.-]*|(?:etc|usr|var|tmp|opt|home|Users|private|bin|sbin|"
    r"Library|Volumes|System|dev|proc|root|srv|mnt|Applications|run|sys|boot|lib|data|app|workspace)\b)(?![\w/])"
    r"|\b[A-Za-z]:\\[^\s,;)\]»\"'<>|]+"
    # Относительный путь (ревью #367, круг 6): «notes/review-fixture.txt» — сегменты через «/» и расширение файла,
    # или три и больше латинских сегмента с буквой («src/app/main»). «10/16 ГБ» и «и/или» остаются.
    r"|(?<![\w./\\-])[\w.-]+(?:/[\w.-]+)+\.[A-Za-z][A-Za-z0-9]{0,7}\b(?![\w/])"
    r"|(?<![\w./\\-])(?=[A-Za-z0-9_.-]*[A-Za-z_])[A-Za-z0-9_.-]+(?:/(?=[A-Za-z0-9_.-]*[A-Za-z_])[A-Za-z0-9_.-]+){2,})")
# Имя поля в кавычках и число в кавычках тоже (круг 7): «"chat_id": 7654321», «"from_id": "-100…"».
_CHAT_HANDLE = re.compile(r"(?:\bchat[_ -]?id|\bchat|\buser[_ -]?id|\bpeer(?:[_ -]?id)?|\b(?:tg|telegram|from|sender|owner)[_ -]?id)"
                          r"[\"'»”]?(?>\s*)(?:[:=#](?>\s*))?[\"'«“]?-?\d{5,}", re.IGNORECASE)  # пробелы — один раз (круг 11)
# Даты и время прячутся от поиска номеров и возвращаются как были.
_DATES = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?"
                    r"|\b\d{4}-\d{2}\b(?!-)"
                    r"|(?<![\d.])\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2})(?![.\d])"
                    r"|\b\d{1,2}:\d{2}(?::\d{2})?\b")
_DIGIT_RUN = re.compile(r"\d{9,}")
_PHONE_LIKE = re.compile(r"(?<![\d\w])\+?\(?\d(?:[\d().\-/]|" + _SEP + r")+\d")
_SEP_RE = re.compile(_SEP)
_LOCAL_PHONE = re.compile(r"\d{3}[-.]\d{2}[-.]\d{2}")
# Суммы, как их пишут сводка и вкладки: «1 234 567», «1 234 567,89», «1 234 567.89», «4 990.00», «12.50».
_AMOUNT = re.compile(r"(?:\d{1,3}(?:" + _SEP + r"\d{3})+|\d{1,7})(?:[.,]\d{1,2})?")
# Сумма — только рядом с валютой (ревью #367, круг 3): знак или код сразу до или сразу после числа.
_CODES = r"(?:RUB|EUR|USD|GBP|CHF|JPY|CNY|KZT|UAH|VND|THB|TRY|AED)"
# После числа могут идти копейки («916 000 000,50 USD»): `_PHONE_LIKE` останавливается на запятой.
_CURRENCY_AFTER = re.compile(r"(?:[.,]\d{1,2})?" + _SEP + r"?(?:[₽€$£¥₸₴]|(?:руб|коп)(?:л[а-яё]*|е[а-яё]*)?\.?(?![а-яё])"
                             r"|р\.|" + _CODES + r"\b)")
_CURRENCY_BEFORE = re.compile(r"(?:[₽€$£¥₸₴]|(?<![A-Za-z])" + _CODES + r")[−\-]?" + _SEP + r"?$")
# «Телефон 916 000 000», «тел.: …», «номер — …», «WhatsApp …»: после такой метки группы цифр — номер, даже с валютой.
_PHONE_LABEL = re.compile(r"(?:телефон\w*|тел\.?|моб\w*|номер\w*|phone|tel\.?|mobile|whats\s?app|sms|смс)"
                          r"[\W_]{0,6}$", re.IGNORECASE)


def _phone(match: re.Match) -> str:
    value, text = match.group(0), match.string
    digits = sum(c.isdigit() for c in value)
    labelled = bool(_PHONE_LABEL.search(text[max(0, match.start() - 24):match.start()]))
    money = (not labelled and not value.startswith("+") and _AMOUNT.fullmatch(value) is not None
             and (_CURRENCY_AFTER.match(text, match.end()) is not None
                  or _CURRENCY_BEFORE.search(text[max(0, match.start() - 8):match.start()]) is not None))
    if money:
        return value  # «1 234 567 890 ₽» и «$1 234 567.89» — суммы, а не телефоны
    if digits >= 9 or (value.startswith("+") and digits >= 7) or _LOCAL_PHONE.search(value) or (
            labelled and digits >= 6):
        return NUMBER
    return value


def _numbers(text: str) -> str:
    kept: list[str] = []

    def hide(match: re.Match) -> str:
        kept.append(match.group(0))
        return f"\x01{len(kept) - 1}\x02"

    text = _DATES.sub(hide, text)
    text = _DIGIT_RUN.sub(NUMBER, text)
    text = _PHONE_LIKE.sub(_phone, text)
    return re.sub(r"\x01(\d+)\x02", lambda m: kept[int(m.group(1))], text)


def scrub(text: object) -> str:
    """Убрать из текста для модели всё приватное; повторная очистка ничего не меняет."""
    text = str(text if text is not None else "").replace("\x00", "").replace("\x01", "").replace("\x02", "")
    text = _AUTH_HEADER.sub(lambda m: f"{m.group(1)}: {HIDDEN}", text)
    for pattern in _TOKENS:
        text = pattern.sub(HIDDEN, text)
    text = _AUTH_SCHEME.sub(lambda m: f"{m.group(1)}{m.group(2)}{HIDDEN}", text)
    text = _URL.sub("[ссылка]", text)
    text = _BARE_URL.sub("[ссылка]", text)
    text = _EMAIL.sub("[почта]", text)
    text = _KEY_VALUE.sub(lambda m: f"{m.group('key')}{m.group('sep')}{HIDDEN}", text)
    text = _CODE_BEFORE.sub(HIDDEN, text)
    text = _PASSWORD_WORD.sub(lambda m: f"{m.group('key')}{m.group('sep')}{HIDDEN}", text)
    text = _SHORT_CODE.sub(lambda m: f"{m.group('key')}{m.group('sep')}{HIDDEN}", text)
    text = _CHAT_HANDLE.sub(lambda m: re.sub(r"-?\d{5,}", NUMBER, m.group(0)), text)
    text = _PATH.sub("[путь]", text)
    text = _HEX.sub(HIDDEN, text)
    text = _LONG_TOKEN.sub(HIDDEN, text)
    return _numbers(text)


def fence(text: str) -> str:
    """Данные внутри <digest>…</digest> и других блоков не могут закрыть блок или открыть свой: «<» → «‹»."""
    return re.sub(r"<(?=/?\s*[A-Za-z!?])", "‹", str(text or ""))
