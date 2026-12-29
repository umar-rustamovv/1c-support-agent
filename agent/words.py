"""Слова в одном виде: «Шаҳзод», «Shahzod», «Шахзода» и «Shaxzodning» должны совпасть."""
from __future__ import annotations

import re
from datetime import date, timedelta
from difflib import SequenceMatcher

_LETTERS = dict(zip("абвгдезийклмнопрстуфхыэўқғҳ", "abvgdeziyklmnoprstufhieokgh")) | {
    "ё": "yo", "ж": "j", "ц": "s", "ч": "ch", "ш": "sh", "щ": "sh", "ю": "yu", "я": "ya", "ъ": "", "ь": ""}
_CYRILLIC = str.maketrans(_LETTERS)
_SAME = ((re.compile("['`ʻʼ‘’]"), ""), (re.compile("kh|x"), "h"), (re.compile("zh|dj"), "j"), (re.compile("ts"), "s"),
         (re.compile("q"), "k"), (re.compile("w"), "v"), (re.compile("c(?!h)"), "k"), (re.compile(r"([a-z])\1+"), r"\1"))
_TOKEN = re.compile(r"[a-z0-9]+(?:/[a-z0-9]+)*")
# Окончания: узбекские и русские падежи
_ENDINGS = ("larning", "nikini", "ning", "niki", "lar", "dan", "ni", "ga", "ka", "da",
            "om", "em", "oy", "ey", "ya", "yu", "a", "u", "i", "y", "e")


def latin(text: str) -> str:
    text = text.lower().translate(_CYRILLIC)
    for pattern, replacement in _SAME:
        text = pattern.sub(replacement, text)
    return text


def tokens(text: str) -> list[str]:
    return _TOKEN.findall(latin(text))


def originals(text: str) -> dict[str, str]:
    """{слово в общем виде: как его написали}"""
    found: dict[str, str] = {}
    for word in re.findall(r"[^\W_]+(?:['`ʻʼ‘’/][^\W_]+)*", text):
        for token in tokens(word)[:1]:
            found.setdefault(token, word)
    return found


def stems(word: str) -> list[str]:
    """Слово и оно же без падежных окончаний."""
    found = [word]
    for ending in _ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            found.append(word[:-len(ending)])
    return list(dict.fromkeys(found))


def alike(a: str, b: str) -> float:
    """0..1: насколько похожи два слова. Короткие и с цифрами только при полном совпадении."""
    if a == b:
        return 1.0
    if min(len(a), len(b)) < 4 or any(c.isdigit() for c in a + b):
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def same_person(a: str, b: str) -> bool:
    """Один ли человек: «Qo‘Chqorov Azizxon» и «KUCHKOROV AZIZKHON» да, однофамильцы нет. Порядок: фамилия, имя, отчество."""
    first, second = tokens(a)[:3], tokens(b)[:3]
    if min(len(first), len(second)) < 2:
        return False
    return all(alike(x, y) >= (0.8 if n < 2 else 0.7) for n, (x, y) in enumerate(zip(first, second)))


# ── язык ──
_UZBEK = set("""salom assalomu alaykum rahmat bugun kecha hafta oy kancha necha nechta kim kimning bormi bor yok kerak kani
    savdo savdosi sotuv sotuvi sotdi sotgan karz karzi karzim koldi koldik tolov tolovi tolandi tushdimi tushgan zakazi
    buyurtma holati nima boldi menga mening meniki men omborda skladda ayting ayta korib bering berila beringlar shuni buni buyam shuyam shunga iltimos kere kk hozir hozi hoz hop
    aka oka okam okala akalar sinim togirlab togilab yopib yopip kilib kiling kilish uchun bilan lekin lekn endi keyin yana nega nimaga shunaka unaka bunaka
    manda bizada boladi boldimi tayor aleykum alekum yahshimisiz yahshimisila rahmet mumkin kachon ertaga otkazib kaytarib almashtirib ozgartirib uchun shu otgan yordam
    kilib keldimi keldi mijoz sotuvchi ekan ekanmi ham haman hamma yozing pul kurs dolar nechi narhi""".split())
_UZBEK_ENDING = re.compile(r"\w{2}(?:yapti|yapman|yapsiz|yapmiz|vot[iy]|ganmi|gande|magan|v[oi]r(?:ing|ila|dim)|berila|bering|larni|dagi|ning)$")
_RUSSIAN = set("""skolko prodal prodala prodano prodaji prodaj zakaz zakazu zakazi dolg dolga oplata oplati est li chto kto
    segodnya vchera nedelyu nedelya mesyas za po na u net da kakoy kak gde ostatok ostalos sklade spasibo zdravstvuyte
    privet pokaji skaji dolara""".split())


def language(text: str, before: str = "ru") -> str:
    if re.search("[ўқғҳ]", text.lower()):
        return "uz_cyrl"
    words = set(tokens(text))
    uzbek = len(words & _UZBEK) + sum(bool(_UZBEK_ENDING.search(word)) for word in words - _UZBEK)
    russian = len(words & _RUSSIAN)
    # Одинаковые слова (kurs, zakaz) ничего не решают, спорное остаётся на прежнем языке.
    if re.search("[а-яё]", text.lower()):
        return "uz_cyrl" if uzbek > russian else "ru" if russian or before == "uz_latn" else before
    if uzbek != russian:
        return "uz_latn" if uzbek > russian else "ru"
    return before


# ── период ──
_MONTHS = ("yanvar", "fevral", "mart", "aprel", "may", "iyun", "iyul", "avgust", "sentabr", "oktabr", "noyabr", "dekabr")
_MONTH = r"(yanvar|fevral|mart|aprel|ma[ye]|iyun|iyul|avgust|sentya?br|oktya?br|noyabr|dekabr)(?:a|ya|e|i|da|dagi|ning|niki|gacha)?\b"
_D = r"(?<![\d./])(\d{1,2})\.(\d{1,2})(?:\.(\d{4}|\d{2}))?(?![\d/])"
_AGO = r"(proshl\w*|otgan|utgan)"


def period(text: str, today: date) -> tuple[date, date, str] | None:
    """(с, по, текст без слов о дате) или None, если дату не назвали."""
    line = latin(text)

    def day(d, m, y=None) -> date:
        year = int(y) + (2000 if len(str(y)) == 2 else 0) if y else today.year
        found = date(year, int(m), int(d))
        return found if y or found <= today else found.replace(year=year - 1)

    def month(name: str) -> int:
        name = name.replace("tyabr", "tabr").replace("mae", "may")
        return _MONTHS.index(name) + 1

    def whole(first: date) -> tuple[date, date]:
        return first, (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)

    monday = today - timedelta(days=today.weekday())
    first = today.replace(day=1)
    rules = (
        (_D + r"\s*(?:-|–|—|po|dan)\s*" + _D, lambda m: (day(m[1], m[2], m[3] or m[6]), day(m[4], m[5], m[6]))),
        (_D, lambda m: (day(m[1], m[2], m[3]),) * 2),
        (r"(?<!\d)(\d{1,2})\s*(?:-|–|—|po|dan)\s*(\d{1,2})[\s-]*" + _MONTH,
         lambda m: (day(m[1], month(m[3])), day(m[2], month(m[3])))),
        (r"(?<!\d)(\d{1,2})[\s-]*" + _MONTH, lambda m: (day(m[1], month(m[2])),) * 2),
        (r"\b(?!maya\b|marta\b)" + _MONTH, lambda m: whole(day(1, month(m[1])))),
        (r"\b(?:poza\w*vchera|kechadan oldin\w*)\b", lambda m: (today - timedelta(days=2),) * 2),
        (r"\b(?:segodnya\w*|bugun\w*)\b", lambda m: (today, today)),
        (r"\b(?:vchera\w*|kecha\w*)\b", lambda m: (today - timedelta(days=1),) * 2),
        (_AGO + r"\s+(?:nedel\w*|hafta\w*)", lambda m: (monday - timedelta(days=7), monday - timedelta(days=1))),
        (_AGO + r"\s+(?:mesya\w*|oy\w*)", lambda m: whole((first - timedelta(days=1)).replace(day=1))),
        (r"(?<!\d)(\d{1,3})\s*(?:dn[a-z]*|den\w*|kun\w*)\b",
         lambda m: (today - timedelta(days=max(int(m[1]), 1) - 1), today)),
        (r"\b(?:(?:et\w+|bu|shu|tekush\w*)\s+)?(?:nedel\w*|hafta\w*)", lambda m: (monday, today)),
        (r"\b(?:(?:et\w+|bu|shu|tekush\w*)\s+)?(?:mesya\w*|oy(?:da|lik|i|ning)?)\b", lambda m: (first, today)),
        (r"\b(?:(?:et\w+|bu|shu|tekush\w*)\s+)?(?:god|goda|godu|yil\w*)\b", lambda m: (today.replace(month=1, day=1), today)),
    )
    for pattern, build in rules:
        found = re.search(pattern, line)
        if not found:
            continue
        try:
            start, end = build(found)
        except ValueError:  # 32.13 это не дата
            continue
        if start <= end:
            return start, min(end, today) if start <= today else end, line[:found.start()] + " " + line[found.end():]
    return None
