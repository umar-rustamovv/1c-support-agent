"""О чём спрашивают. Бот сравнивает сообщение с примерами из обучение/фразы.txt: больше примеров, лучше понимает."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path

from .config import ROOT
from .guard import find_orders, hide_orders
from .names import Names
from .words import alike, latin, originals, period, tokens

FILE = ROOT / "обучение" / "фразы.txt"
SURE, SURE_TALK = 0.5, 0.7  # ниже этого сходства вопрос считается непонятым
MARKS = {"{заказ}": "ORDER", "{имя}": "NAME", "{товар}": "ITEM", "{дата}": "DATE"}
KINDS = ("продажи", "заказ", "заказы клиента", "долг", "оплаты", "склад", "закупки", "курс",
         "человек", "не умею", "привет", "спасибо", "кто ты", "помощь")
# Главные слова темы. Нужны, когда в вопросе нет ни номера заказа, ни товара: «магазин откроется позже» это не про склад.
_KEYS = {"продажи": "prod sot savd viruch reyting", "заказ": "zakaz buyurt", "заказы клиента": "zakaz buyurt",
         "долг": "dolg dolj karz prosroch plat tolov", "оплаты": "oplat opla tolov plat pul", "склад": "sklad osta nalichi ombor koldi",
         "закупки": "prihod fakt zakup kirim harid postavsh", "курс": "kurs dolar"}
_KEYS = {kind: tuple(words.split()) for kind, words in _KEYS.items()}
_IN_STOCK = (*_KEYS["склад"], "est", "bormi", "bor", "skolko", "necha", "ostal")
# Данные 1С бот показывает, только если о них спросили: «кеча касса ёпишми, продажани суммаси бу» это рассказ
_ASKING = re.compile(r"\?|\b(?:kto|chto|skolk\w*|kako\w*|kaki\w*|gde|kogda|est|li|poka[jz]\w*|da[yv]\w*|prover\w*|posmotr\w*|ostat\w*|nalichi\w*|kim(?:ga|da|ni|dan|lar|ning)?|kanch\w*|nech\w*|"
                     r"kaer\w*|kayer\w*|kachon|kays\w*|kana[kd]\w*|korsat\w*|spisok|reyting\w*|top|bor|bil|koldik\w*|koldig\w*)\b|\w[iaou]?mi\b")
_TALK = ("привет", "спасибо", "кто ты", "помощь")
BY_ORDER = ("заказ", "долг", "оплаты")
_FILLERS = set("a i va v na po u za s k o ob do ot iz pj plz iltimos pojaluysta aka opa uka brat jon ham je zhe li mi ya "
               "to eto bu shu bir ta sht vot nu ha da i kilinganmi kilindimi kilingan".split())  # «сделано ли» бывает и про оплату, и про приход
_ME = {"moi", "moy", "moya", "moe", "moih", "ya", "men", "mening", "meniki", "ozim", "ozimning", "menya"}
# Просьба что-то сделать в базе. Бот 1С не меняет, это всегда человеку. «Проведён» сюда не попадает.
_DO = re.compile(r"\b(?:provedi(?:te)?|isprav(?:t?e|i|ite|yte)|udali(?:te)?|otmeni(?:te)?|izmeni(?:te)?|pomenya(?:y|yte)|"
                 r"verni(?:te)?|sdelay(?:te)?|dobav(?:t?e|i|ite)|sozda(?:y|yte)|perenesi(?:te)?|zakroy(?:te)?|otkroy(?:te)?|"
                 r"oformi(?:te)?|vnesi(?:te)?|spishi(?:te)?|"
                 r"(?:ochir|ozgartir|tuzat|kaytar|otkaz|yop|och|kosh|kirit|almashtir)(?:ing|ib(?! (?:koy|kuy|berdi|berama|kob|kop))|vor(?:i[nl]|as|ol|sez)\w*)|"
                 r"togrila(?:ng|b)\w*|bekor kil\w*|kilib ber(?:i[nlz]|o ?[il]|ola|sez|sa?n?giz|vor(?:i[nl]|as|ol|sez)|as[iy]z)\w*)\b")


@dataclass(frozen=True)
class Asked:
    kind: str = ""  # пусто: не понял
    score: float = 0.0
    orders: tuple[str, ...] = ()
    sellers: dict[str, str] = field(default_factory=dict)
    me: bool = False
    dates: tuple[date, date] | None = None
    items: tuple[str, ...] = ()
    rest: tuple[str, ...] = ()  # незнакомые слова: возможно, имя клиента или поставщика
    words: int = 0

    @property
    def has_slots(self) -> bool:
        return bool(self.orders or self.sellers or self.dates or self.items)


def parse_examples(text: str) -> tuple[list[tuple[str, str]], list[str]]:
    """([(вид, фраза)], ошибки)"""
    kind, found, errors = "", [], []
    for number, line in enumerate(text.splitlines(), 1):
        line = line.split("#")[0].strip()
        if not line:
            continue
        head = re.fullmatch(r"\[(.+)]", line)
        if head:
            kind = head[1].strip().lower()
            if kind not in KINDS:
                errors.append(f"фразы.txt, строка {number}: раздела «{kind}» нет")
                kind = ""
        elif kind:
            found.append((kind, line))
    return found, errors


def _example_words(phrase: str) -> set[str]:
    marks = {mark for sign, mark in MARKS.items() if sign in phrase}
    for sign in MARKS:
        phrase = phrase.replace(sign, " ")
    return marks | {word for word in tokens(phrase) if word not in _FILLERS}


class Understanding:
    def __init__(self, names: Names, knowledge=None, path: Path = FILE) -> None:
        self.names, self.knowledge, self.path = names, knowledge, path
        self._stamp = None
        self._examples: list[tuple[str, set[str], float]] = []
        self._weight: dict[str, float] = {}
        self._mapped: dict[str, str] = {}
        self.errors: list[str] = []

    def refresh(self) -> None:
        questions = self.knowledge.questions() if self.knowledge else []
        stamp = (self.path.stat().st_mtime_ns if self.path.exists() else 0, tuple(questions))
        if stamp == self._stamp:
            return
        text = self.path.read_text(encoding="utf-8-sig") if self.path.exists() else ""
        pairs, self.errors = parse_examples(text)
        # Вопросы из знаний тоже примеры: «знание:3» значит ответ номер 3.
        pairs += [(f"знание:{n}", question) for n, question in enumerate(questions)]
        examples = [(kind, words) for kind, phrase in pairs if (words := _example_words(phrase))]
        kinds: dict[str, set[str]] = {}
        for kind, words in examples:
            for word in words:
                kinds.setdefault(word, set()).add(kind)
        total = len({kind for kind, _ in examples}) or 1
        self._weight = {word: math.log(1 + total / len(where)) for word, where in kinds.items()}
        self._examples = [(kind, words, self._norm(words)) for kind, words in examples]
        self._mapped, self._stamp = {}, stamp

    @property
    def examples(self) -> int:
        return sum(not kind.startswith("знание") for kind, _, _ in self._examples)

    def _norm(self, words) -> float:
        return math.sqrt(sum(self._weight[word] ** 2 for word in words))

    def known(self, word: str) -> str:
        """Ближайшее слово из примеров или пусто: «прадал» и «продали» это «продал»."""
        if word in self._weight:
            return word
        if word not in self._mapped:
            best, score = "", 0.0
            for other in self._weight:
                if other.isupper():
                    continue
                common = next((i for i, (a, b) in enumerate(zip(word, other)) if a != b), min(len(word), len(other)))
                # Общих букв слишком мало: сходство заведомо ниже 0.8, точный счёт не нужен. Он медленный
                need = 0.4 * (len(word) + len(other))
                close = min(len(word), len(other)) >= need and sum(map(set(other).__contains__, word)) >= need
                same = alike(word, other) if close else 0.0
                if common >= 4 and common >= 0.65 * max(len(word), len(other)):
                    same = max(same, 0.85)
                if same > score:
                    best, score = other, same
            self._mapped[word] = best if score >= 0.8 else ""
        return self._mapped[word]

    def ask(self, text: str, today: date, staff: bool = True) -> Asked:
        """Разобрать одно сообщение. Для чужих имена продавцов и товары не ищем."""
        self.refresh()
        orders = find_orders(text)
        text = hide_orders(text)
        do = bool(_DO.search(latin(text)))
        when = period(text, today)
        words = tokens(when[2] if when else text)
        me = any(word in _ME for word in words)
        words = [word for word in words if word not in _FILLERS and word not in _ME]
        count = len(words)

        sellers, used, items = {}, set(), []
        if staff:
            # «ок» это согласие, а «oq a55» это белый: слово из примеров считаем прозвищем только рядом с товаром.
            plain = self.names.translate([word for word in words if word not in self._weight])
            near_item = any(self.names.is_product(word) for word in plain)
            words = [new for word in words
                     for new in (self.names.translate([word]) if near_item or word not in self._weight else [word])]
            fresh = [word for word in words if word not in self._weight]
            sellers, used = self.names.seller(fresh, fuzzy=False)
            left = [word for word in fresh if word not in used]
            items = [word for word in left if self.names.is_model(word)]
            left = [word for word in left if word not in items and not self.known(word)]
            goods = [word for word in left if self.names.is_product(word)]
            # «Есть чехол?» это про склад, а «чехол порвался» нет: обычному слову нужно слово о наличии.
            asks_stock = any(word.startswith(_IN_STOCK) for word in words)
            if goods and (items or asks_stock):
                items += goods
                left = [word for word in left if word not in goods]
            if left and not asks_stock and not any(c.isdigit() for word in items + left for c in word):
                left, items = left + items, []  # «printer сломался»: марка без модели и непонятное слово
            if not sellers:
                sellers, used = self.names.seller(left)
        rest = [word for word in words if word not in used and word not in items and not self.known(word)]
        if items:  # «8/256», «15», «pro» рядом с моделью тоже часть названия
            items = [word for word in words if word in items or word in rest and any(c.isdigit() for c in word)]
            rest = [word for word in rest if word not in items]

        found = {self.known(word) for word in words if word not in used and word not in items} - {""}
        found |= {mark for mark, there in (("ORDER", orders), ("NAME", sellers or me), ("ITEM", items), ("DATE", when)) if there}
        kind, score = self._closest(found, len(rest), words)
        if score < SURE and not rest and count <= 3:  # «какой долг?», «приход»: одно главное слово
            only = [name for name, keys in _KEYS.items() if any(word.startswith(keys) for word in words)
                    and (not orders or name in BY_ORDER)]
            kind, score = (only[0], SURE) if len(only) == 1 else (kind, score)
        if do:
            kind, score = "человек", 1.0
        if kind in ("продажи", "склад", "закупки", "оплаты", "долг") and score < 0.85 and not (_ASKING.search(latin(text)) if count > 4 else orders or items or sellers or when or _ASKING.search(latin(text))) \
                or kind == "склад" and not items and not re.search(r"sklad|ostat|nalichi|ombor", latin(text)):
            kind, score = "", 0.0
        written = originals(text)
        return Asked(kind if score >= (SURE_TALK if kind in _TALK else SURE) else "", round(score, 2), tuple(orders), sellers, me,
                     when[:2] if when else None, tuple(items), tuple(written.get(word, word) for word in rest), count)

    def _closest(self, found: set[str], strangers: int, said: list[str]) -> tuple[str, float]:
        found = {word for word in found if word in self._weight}
        own = sum(self._weight[word] ** 2 for word in found)
        best = ("", 0.0)
        for kind, words, norm in self._examples:
            if kind == "закупки" and "ORDER" in found:
                continue  # у прихода от поставщика нет номера договора клиента
            common = found & words
            if common - set(MARKS.values()):  # один номер, имя или дата ещё не вопрос
                # Незнакомые слова в вопросе о 1С обычно имя, а рядом с «что делать» это другая беда: зовём человека.
                size = math.sqrt(own + strangers * (4 if kind in _TALK else 0.2))
                score = sum(self._weight[word] ** 2 for word in common) / (norm * size)
                if score > best[1] and (score >= 0.85 or self._on_topic(kind, found, strangers, said)):
                    best = kind, score
        return best

    @staticmethod
    def _on_topic(kind: str, found: set[str], strangers: int, said: list[str]) -> bool:
        if kind not in _KEYS or found & {"ORDER", "ITEM"} or kind == "продажи" and "NAME" in found and not strangers:
            return True
        return any(word.startswith(_KEYS[kind]) for word in said)

    def teach(self, question: str, kind: str, today: date) -> str:
        """Записать вопрос примером. Имена, номера и даты заменяются метками, чужие данные в файл не попадают."""
        asked = self.ask(question, today)
        rest = {token for word in asked.rest for token in tokens(word)}
        words = [word for word in tokens(self._bare(question, today)) if word not in _FILLERS and word not in asked.items
                 and word not in rest]
        if asked.sellers:
            _, used = self.names.seller(words)
            words = [word for word in words if word not in used]
        if len(words) < 2:  # почти все слова новые: они и есть то, чему учат
            words += sorted(word for word in rest if not any(c.isdigit() for c in word))
        marks = [sign for sign, there in zip(MARKS, (asked.orders, asked.sellers, asked.items, asked.dates)) if there]
        phrase = " ".join(words + marks)
        if words:
            with self.path.open("a", encoding="utf-8") as file:
                file.write(f"\n[{kind}]\n{phrase}\n")
        return phrase if words else ""

    @staticmethod
    def _bare(question: str, today: date) -> str:
        text = hide_orders(question)
        when = period(text, today)
        return when[2] if when else text


def merge(now: Asked, before: Asked) -> Asked:
    """«А вчера?» после «сколько продал Акмал»: недостающее берём из прошлого вопроса."""
    return replace(now, kind=now.kind or before.kind, score=now.score if now.kind else before.score,
                   orders=now.orders or before.orders, sellers=now.sellers or ({} if now.me else before.sellers),
                   me=now.me or (before.me and not now.sellers), dates=now.dates or before.dates,
                   items=now.items or before.items, rest=now.rest or before.rest)
