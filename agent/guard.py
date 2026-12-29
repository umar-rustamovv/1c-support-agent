"""Личные данные прячем, номера заказов узнаём в любом написании."""
from __future__ import annotations

import re

_MASKS = (
    (re.compile(r"(?<!\d)\d{4}([ -]?)\d{4}\1\d{4}\1\d{4}(?!\d)"), "[номер карты скрыт]"),
    (re.compile(r"(?<!\d)\d{14}(?!\d)"), "[ПИНФЛ скрыт]"),
    (re.compile(r"(?<!\w)(?:[A-Za-z]{2}\d{7}|[A-Z]{2} \d{7})(?!\w)"), "[паспорт скрыт]"),
    (re.compile(r"(?i)(?<!\w)(код|kod|code|sms|смс)(\D{0,10})\d{4,6}(?!\d)"), r"\1\2[код скрыт]"),
)
# ON-26/02747, «он 26/2747», «on26/02747»
_ORDER = re.compile(r"(?<!\w)([^\W\d_]{1,4})[ -]?(\d{2}) ?/ ?(\d{1,6})(?!\w)")
_CYRILLIC = str.maketrans("ОНАВЕКМРСТХ", "ONABEKMPCTX")


def mask(text: str) -> str:
    """Убирает карты, ПИНФЛ, паспорта и коды из SMS."""
    for pattern, replacement in _MASKS:
        text = pattern.sub(replacement, text)
    return text


def _is_order(match: re.Match) -> bool:
    # «Note 12/256» это память телефона: без ON или чёрточки нужен длинный номер.
    prefix = match[1].upper().translate(_CYRILLIC)
    return prefix.isascii() and (prefix == "ON" or "-" in match[0] and len(match[3]) >= 3 or len(match[3]) >= 5)


def find_orders(text: str) -> list[str]:
    return list(dict.fromkeys(f"{m[1].upper().translate(_CYRILLIC)}-{m[2]}/{m[3].zfill(5)}"
                              for m in _ORDER.finditer(text) if _is_order(m)))


def hide_orders(text: str) -> str:
    return _ORDER.sub(lambda m: " " if _is_order(m) else m[0], text)
