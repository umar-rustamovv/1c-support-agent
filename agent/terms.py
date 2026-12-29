"""Соглашение и график рассрочки: что просят поставить. 1С здесь НЕ меняется.

Изучено 27.12.2026 на заказах с 15.09.2026: срок рассрочки Demo это соглашение «12 месяцев», «24 месяцев» и т. д.,
у партнёров (Alifshop, IMAN PAY, Uzum Nasiya) своё соглашение и один платёж на всю сумму, продажа за наличные это «типовое соглашение».
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal

CASH = "UZS типовое соглашение без договора"
AGREEMENTS = (  # по словам из чатов, текст уже латиницей через fixes.plain
    (r"\bimanum\W?sam\w*", "IMANUM-SAMSUNG Marketplace"), (r"\bimanum", "IMANUM marketplace"), (r"\bperech[ei]s\w*", "Перечисление"), (r"\biman\w*", "IMAN PAY"), (r"\balif\w* mol\w*", "Alif Moliya"),
    (r"\balif ?shop\w*|\balif\w* mark\w*|\bmark[ie]t?ple\w* alif\w*", "Alifshop Marketplace"), (r"\buzum\w* nas\w*|\buzum\w*", "Uzum Nasiya"),
    (r"\bamanat\w*", "Amanat Pay"), (r"\bishonch\w*", "Ishonch nasiya"), (r"\btbc\b|\btbs\b", "TBC Nasiya"), (r"\bolcha\w*", "Olcha Market"), (r"\bvariant nas\w*", "Variant nasiya"),
    (r"\btipov\w*|\bnaht\w*|\bnahd\w*|\bnakd\w*|\bnalich\w*", CASH))
_MONTHS = re.compile(r"\b(\d{1,2}) ?(?:oy|mes)\w*")
_CHANGE = re.compile(r"\bsogl[ao]sh|\btipov")  # просят именно поменять, а не вспоминают, как продали
_MAKE = r"\w*(?! (?:sot|olg|old))(?: \w+){0,2} (?:k[io]?l?i?[bp]\b|kib|koy|kvor|kivor|[ou]zgart|almash|otka[zs])"
_WRONG = r"\w*(?: \w+){0,2} (?:bo[bp]? ?k[ao]|korsat|turi|ketib|ket[bp])"
_DAY = re.compile(r"\b(\d{1,2})(?: ?(?:chi|chislo|si)\b)? ?(?:sana|kun|chislo|chi\b)")
_DAYS = re.compile(r"\btolov\w* (?:kun|sana|vaht)|\bhar oy")
_MONTH = {name: n for n, name in enumerate(("yanvar", "fevral", "mart", "aprel", "may", "iyun", "iyul", "avgust", "sent", "okt", "noyabr", "dekabr"), 1)}
_DATE = re.compile(rf"\b(\d{{1,2}})[ .-]*({'|'.join(_MONTH)})\w*?ga\b|\b(\d{{1,2}})\.(\d{{1,2}})\.(?:20)?\d\d ?\w{{0,2}} (?:ga|koy|k[io]?l?i?b)|\b(\d{{1,2}})\.(\d{{1,2}})\.(?:20)?\d\d ?ga\b")
_TO_DAY = re.compile(r"\b(\d{1,2})[ -]?(?:chi|si|sana)?ga\b")
_PAYING = re.compile(r"\btol[ao]v")
_FIRST = re.compile(r"predoplat|\bbosh\w* ?tol|pervonach|\b1 ?oyga|\bbirinchi|\bdoplat")


@dataclass(frozen=True)
class Terms:
    agreement: str = ""
    months: int = 0
    monthly: Decimal = Decimal(0)
    first: Decimal = Decimal(0)  # первый взнос, если его назвали отдельно
    total: Decimal = Decimal(0)  # назвали только общую сумму
    day: int = 0  # в какой день месяца платить
    start: tuple[int, int] = (0, 0)  # первый платёж: (день, месяц)


def usual(stages) -> tuple[int, Decimal]:
    """(сколько платежей, обычный платёж) в графике заказа."""
    sums = [amount for _, amount in stages]
    return (len(sums), Counter(sums).most_common(1)[0][0]) if sums else (0, Decimal(0))


def wanted(said: str, sums: tuple[Decimal, ...], total: Decimal, months_now: int = 0) -> Terms:
    """Что просят. said: латиницей. sums: суммы из просьбы. Месячный платёж от общей суммы отличаем по сумме заказа."""
    found = {name: pattern for pattern, name in AGREEMENTS if re.search(pattern, said)}
    for part, whole in (("IMAN PAY", "IMANUM marketplace"), ("IMAN PAY", "IMANUM-SAMSUNG Marketplace"), ("IMANUM marketplace", "IMANUM-SAMSUNG Marketplace")):
        if whole in found:
            found.pop(part, None)
    if len(found) > 1:  # «алифдан наҳтга»: куда, то с «ga»; «имандан сотилган, типовое бўб қолган»: неверное то, что «бўб қолган»
        right = [name for name, pattern in found.items() if re.search(rf"(?:{pattern})(?<=ga)\b|(?:{pattern}) (?:sotil|chik)", said)]
        fine = [name for name, pattern in found.items() if not re.search(rf"(?:{pattern}){_WRONG}", said)]
        found = {name: found[name] for name in (right if len(right) == 1 else fine if len(fine) == 1 else found)}
    found = {name: pattern for name, pattern in found.items() if not re.search(rf"adashib (?:{pattern})", said)}  # «адашиб иман қивориби»
    if re.search(r"\bkart|\bpredoplat|\bkassa", said) and not _CHANGE.search(said):
        found.pop(CASH, None)  # «картадан ўтиб кетди, нахт қилиб беринг»: это про оплату, а не про соглашение
    if not _CHANGE.search(said):
        found = {name: pattern for name, pattern in found.items() if re.search(rf"(?:{pattern}){_MAKE}", said)}
    months = [int(m) for m in _MONTHS.findall(said) if 2 <= int(m) <= 36]
    term = months[-1] if len(set(months)) == 1 or months and _FIRST.search(said) else 0
    near = lambda value: total and Decimal("0.75") * total <= value <= Decimal("1.4") * total
    count, monthly, first, whole = term or months_now, Decimal(0), Decimal(0), Decimal(0)
    if len(sums) == 1 and term and _FIRST.search(said) and sums[0] < total:  # назвали только первый взнос, остаток делим
        first, monthly = sums[0], Decimal(round((total - sums[0]) / term / 1000) * 1000)
    elif len(sums) == 1:
        if count > 1 and near(sums[0] * count):
            monthly = sums[0]
        elif near(sums[0]):
            whole = sums[0]
    elif len(sums) >= 2 and count > 1:
        pairs = [(a, b) for a in sums[:4] for b in sums[:4] if a != b and near(a + b * count) and not near(b * (count + 1) * 2)]
        equal = [x for x in sums[:4] if near(x * count)]
        if _FIRST.search(said) and len(pairs) == 1:
            first, monthly = pairs[0]
        elif len(equal) == 1:
            monthly = equal[0]
    agreement = next(iter(found)) if len(found) == 1 else ""
    dates = {(int(m[1] or m[3] or m[5]), _MONTH.get(m[2], 0) or int(m[4] or m[6] or 0)) for m in _DATE.finditer(said)} if _PAYING.search(said) or _DAYS.search(said) else set()
    start = next(iter(dates)) if len(dates) == 1 and all(1 <= d <= 31 and 1 <= m <= 12 for d, m in dates) else (0, 0)
    if not start[0] and not dates and _PAYING.search(said) and not re.search(r"\boy ?ga\b", said) and (to_day := _TO_DAY.findall(said)) and not sums:
        said += f" har oy {to_day[-1]} sana"
    day = [] if start[0] else [int(d) for d in _DAY.findall(said) if 1 <= int(d) <= 31] if _DAYS.search(said) else []
    return Terms(agreement or (f"{term} месяцев" if term in (4, 6, 12, 18, 24) and not re.search(r"\d ?oy\w* old|oydan beri", said) else ""), term, monthly, first, whole, day[-1] if len(set(day)) == 1 else 0, start)
