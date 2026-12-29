"""Просьбы исправить что-то в 1С: узнать просьбу, проверить её по 1С, назвать решение.

Сама 1С здесь НЕ меняется, только чтение. Меняет её один doing.py, по команде человека.
Что проверено на настоящей базе: в продажи идёт «Менеджер» из реализации, продавец в заказе на них не влияет.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal

from .asks import asks_price, is_plea, other
from .guard import find_orders, hide_orders
from . import duties
from .moves import way
from .terms import usual, wanted
from .names import Names
from .onec import Order
from .onec_staff import Deal, Paper
from .returns import HERE, NOT_GONE, is_delivery, job
from .staff import Person
from .texts import say
from .words import latin, same_person, stems, tokens

CLOSE_LIMIT = {"USD": Decimal("0.1")}  # остаток, который можно считать копейками
CLOSE_LIMIT_SUM = Decimal(1000)
STATES = ("решено", "план", "вопрос", "человек")  # от лёгкого к трудному
TOPICS = {"продавец": "заказы", "закрыть": "долг", "реализация": "заказы", "оплата": "платежи", "перенос": "платежи",
          "отмена": "заказы", "договор": "заказы", "уточнить": "заказы", "доставка": "заказы", "товар": "склад", "найти": "склад", "внести": "платежи", "пришла": "платежи", "валюта": "платежи"}
# Просьбы, где номер заказа не нужен: их узнаёт asks.py
FREE = ("заявка", "сотрудник", "касса", "маркировка", "приёмка", "доступ", "документ", "товар", "зарплата", "цена",
        "найти", "клиент", "валюта", "оформить", "отчёт", "выйти")
# Эти слова есть в именах пользователей 1С, но это магазины и должности, а не люди
_PLACES = set("kasa kasaga kasir online onlayn sergeli sayram koylik kuylik chilonzor malika namangan yangiyol brandshop brand shop "
              "retail mobile ofis office sklad skladga marketing marketplace kol center colcenter kolcentr menejer "
              "sotuvchi sotuvchini prodaves shu zakaz zakazni zakazdagi dogovor dogovorni shartnoma iltimos asalom asalomu "
              "alekum aleykum alaykum realizatsiya kilib berila bering berin "
              "kuylyu kuylyuk kuylu koylu koyluk akala opala okala operator operatorlar kasir auditor".split())
# Слова, которые есть в названиях товаров, но сами товар не называют
_NOT_GOODS = set("model modeli modelam tovar tovari tavar tavari shu shuni bor yok fakt balans sklad promo kabul kildim korib berila bering iltimos "
                 "narhi rangi seriya seriyasi imei imey zakaz sovga sovgani bizada bzada manda aka uka chikmayapti 1c 1s 1с".split())

_DO = r"(?:ki?b|ki?l|kis|ki?v|kob|kom|bom|bolm|otm|chi[kn]m|utm)"
_SELLER = re.compile(r"\b(?:sotuv?chi|sotiv?chi|sotvuchi|pr[oa]d[ao]v[eia]|prodoves)|\bnom(?:iga|imga|lariga)\b")
_CHANGE = re.compile(r"sotuv?chini|ozgar|uzgar|almash|alish|alma|[ou]tk[ai]z|koy|\bur|adash|hato|notog|kerak|kere|kilib|kiber|\bkib|togir|togil")
_NEWER = re.compile(r"\by[ae]n?gi\w* (?:zakaz|dogovor|dogvr|shartnoma)")  # «янги договорига пулини ўтказиб беринг»
_MOVE = re.compile(r"\b[ou]tk[ai]z")  # «отказиб», «ўтказиб», «откизиб»: перевести на кого-то
_REALIZE = re.compile(rf"\breali[zs]\w*\s+{_DO}|\breali[zs]\w*(?:ga|ni)?\s+(?:yordam|chikm|bosm)|\breali[zs]\w*$")
_CLOSE = re.compile(r"\byop(?!ish(?:gan|di))\w*")
# Без номера «ёпиб беринг» ещё просьба, а «кассани ёпдик» и «ёпиб юборганмиз» уже рассказ
_CLOSE_IT = re.compile(r"\byop\w* ?(?:ber(?:i[nl]|o ?[il]|ola|sez|vor)|k[io]?y?vor(?:i[nl]|as|ol|sez)|yubor(?:i[nl]|as|ol|sez)|koy(?:i[nl]|as)|kerak|kere)|(?:dogov|shartnom|zakaz)\w*.{0,40}\byop")
_MONEY = r"(?:tolov|tolan|oplat|\bpul|klik|click|terminal|kart[ad]|platej)"
_UNSEEN = re.compile(r"tush(?:ma|kan)|korinm|kurinm|korsatma|kursatma|kormay|chikma|kirmag|yechil|yechl|novyy platej")
_CANCEL = re.compile(r"\b(?:otmen|atmen|vozvrat|vazvrat|vz\b)|\bkaytar")
_CONTRACT = re.compile(r"dogov|shartnom|grafi[kg]|\bnarh|\bsena|ras+rochk|oylik")
_FIX = re.compile(r"togir|togil|togri|ozgar|uzgar|kilib|kiber|\bkib|kvor|kivor|tashab|tashen|kerak|kere|korib|\bkosh")
_CENTS = re.compile(r"(?<![\d.,])0[.,]\d{1,2}(?![\d.,])")
_LEFT = re.compile(r"\bkob?[pt]|\bkol(?:di|gan)|\bsom|\bsum|yopilm")  # «0.85 som qobdi»: договор не закрылся из-за копеек
_MAKE = re.compile(r"\bk(?:ili|i|o)[bp] ?ber(?:i[nl]|o ?[il]|ola|sez)|\bkiber|\bk[io]?vor(?:i[nl]|as)|\bkilib koy")
_ASKS = re.compile(r"\b(?:boldimi|bolganmi|tushdimi|tushganmi|yopilganmi|yopildimi|kachon|nechta|necha|kancha)\b")
_COURT = re.compile(r"\bmib|\bsudd?an\b|\bijro|\bispolnitel")  # деньги взыскали через исполнителей
COURT_DAYS, OTHER_DAYS, OTHER_ORDERS = 60, 45, 6
_IMEI = re.compile(r"(?<!\d)\d{15}(?!\d)")
_AMOUNT = re.compile(r"(?<![\w/.,-])(\d{1,3}(?:[ .,]\d{3})+|\d{4,8})(?:[.,]\d{1,2})?(?![\d/]| ?\d{2}\b)")
_THOUSANDS = re.compile(r"(?<![\d.,])(\d{1,3}) ?(?:ming|минг|min\b|мин\b)", re.I)
_PRICE = re.compile(r"\bnarh|\bskidk|\bsikidk|\bchegirma|\bproizvol|\bsum+asini|\bsena\b")
_DISCOUNT = re.compile(r"\bskidk|\bsikidk|\bchegirma")
_GRAPH = re.compile(r"\bgrafi[kg]|\boyga\b|\boylik|\bpredoplat|\bboshlan|\bd[ao]sta[vf]k")  # тут меняется не цена, а рассрочка или доставка
# «Шу договорга пулини киритиб берила», «🟢 Новый платёж … ON-26/…»: деньги пришли, их надо провести на договор
_PAYIN = re.compile(r"kirit|\bkosh|\bkabul|[ou]tk[ai]z|\bulab|\btush[iu]r|tolov\w* (?:ki|kv|olib)|\bnov\w+ plat|\bplatej n")
_BY_CARD = re.compile(r"\bkart|\bnaht|\bnakd|\bklik|\bclick|\bpayme|\bkr\b|\buz ?kr|\bterminal|\bbeznal")
_TERMS = re.compile(r"\bbosh\w* ?tolov|\b\d{1,2} ?oy(?:ga|lik\w*|li)\b|\b\d{1,2} ?oy (?:kil|k[io]?b|bol)|\bgrafi[kg]|tolov\w* (?:kun|sana)|\bpervonachal|\b(?:1|birinchi) ?tol[ou]?vs|\boyli\w* tolov|\bp\w{1,3}doplat|\boy orkaga|"
                    r"\b(?:yanvar|fevral|mart|aprel|may|iyun|iyul|avgust|sent[iy]?abr|okt[iy]?abr|noyabr|dekabr)ga\b")
# «Соглашениясини Иман килиб беринг»: сменить соглашение, а не продавца
_DEAL = re.compile(r"\bsoglash|\bsoglosh|\b(?:iman|alif|uzum|paylater|nas+iya|nahd?|naht|nakd)\w*(?: \w+){0,2} k[io]l?i?[bp] ?(?:ber|koy)")
_ADD = re.compile(r"\bk[ou]sh(?:ib|sa|ish|il|i[mv]|vor)|\bdobavit")  # «шу договорга совғасини қўшиб беринг»
_DELIVERY = re.compile(r"\bd[ao]sta[vf]ka\w* (?:pul|sum|narh)")
_UNDO = re.compile(r"\breali[zs]\w*(?: \w+){0,2} (?:otmen|atmen|voz?vr|ochir)")
_TO_1C = re.compile(r"\b1 ?[ks] ?ga\b.{0,40}\bkosh|\bsotuv?chi(?:ni)? kosh")  # «шуларни 1С га қўшинг, сотувчи қилиб»: завести сотрудника
_PAY_IT = re.compile(r"(?:\bpul|tolov)\w*(?: \w+){0,2} (?:kirit|[ou]tk[ai]z|kosh|ulab)\w*")
_WHERE = re.compile(r"\bkaysi|\bka[iy]?er|\bkim|\bkat[td]a|\btop|\bkorib|\btekshir|\bsotil|\bkarz|\bdogov|\bshartnom")
_COST = re.compile(r"\bsebes|\btan narh")


# Кириллицей пишут то «ў», то «у»: «тўғирлаб» и «тугирлаб», «тўлов» и «тулов», «қўшиб» и «кушиб»
_SPELL = [(re.compile(wrong), right) for wrong, right in (
    (r"\bt[ou][gk]i(?=[rl])", "togi"), (r"\bkush(?=[aiou])", "kosh"), (r"\btul(?=[aou])", "tol"), (r"\but(?=(?:k|g|m|s)[aiu])", "ot"),
    (r"\buzg(?=a)", "ozg"), (r"\bkuy(?!l)", "koy"), (r"\bbul(?=d|g|i|m|s|adi)", "bol"), (r"\bbum(?=a)", "bom"), (r"\byuk(?=mi?\b|\b)", "yok"))]


def plain(text: str) -> str:
    """Как latin, но ещё и с письмом магазинов: «wuni» это «shuni», «kivoring» и «kiworing» одно и то же."""
    text = re.sub(r"w(?=or)", "v", hide_orders(text).lower())
    said = latin(text.replace("w", "sh"))
    for wrong, right in _SPELL:
        said = wrong.sub(right, said)
    return said


@dataclass(frozen=True)
class Wish:
    kind: str
    orders: tuple[str, ...]
    text: str
    amounts: tuple[Decimal, ...] = ()
    imeis: tuple[str, ...] = ()
    raw: str = ""  # как написали: в text буква w уже превращена в sh, для моделей товаров это не годится
    guess: bool = False  # «отказиб беринг» без слова «продавец»: может быть и «проведи», решает найденное имя
    photo: str = ""  # номер заказа прочитан с фото, а не написан
    error: str = ""  # какая ошибка 1С видна на фото, см. photos.ERRORS


@dataclass
class Solution:
    state: str
    topic: str
    lines: list[tuple[str, dict]] = field(default_factory=list)

    def text(self, lang: str) -> str:
        return "\n".join(say(lang, key, **values) for key, values in self.lines)


def amounts(text: str) -> tuple[Decimal, ...]:
    text = _IMEI.sub(" ", hide_orders(re.sub(r"[\u00a0\u202f]", " ", text)))  # суммы копируют из 1С, там особый пробел
    found = [Decimal(re.sub(r"\D", "", m[1])) for m in _AMOUNT.finditer(text)]
    found += [Decimal(m[1]) * 1000 for m in _THOUSANDS.finditer(text)]
    return tuple(dict.fromkeys(x for x in found if x >= 1000))


_PHOTO = re.compile(r"\[на фото: ([^\]]*)\]")  # приписка из photos.note
_BY_ERROR = {"права": "доступ", "занят": "выйти", "икпу": "маркировка", "маркировка": "маркировка", "не проводится": "реализация", "остаток": "реализация", "связь": "доступ"}


def find(text: str) -> Wish | None:
    """Что просят сделать. None: это не просьба исправить, обычный вопрос. Номер и ошибку с фото берём, если их не написали словами."""
    notes = "; ".join(_PHOTO.findall(text))
    if not notes:
        return _find(text)
    body = _PHOTO.sub(" ", text)
    written, seen = find_orders(body), find_orders(notes)
    number = seen[0] if len(set(seen)) == 1 and not written else ""
    error = next(iter(re.findall(r"ошибка: ([^;]+)", notes)), "")
    wish = _find(f"{body}\n{number}" if number else body)
    if error and (wish is None or wish.kind in ("уточнить", "доступ")):
        wish = replace(wish or Wish("", (number,) if number else tuple(written), plain(body), raw=body), kind=_BY_ERROR.get(error, "доступ"))
    return replace(wish, photo=number, error=error) if wish else None


def _find(text: str) -> Wish | None:
    said, orders = plain(text), tuple(find_orders(text))
    imeis = tuple(dict.fromkeys(_IMEI.findall(text)))
    kind, guess = "", False
    if _REALIZE.search(said) and not _ASKS.search(said) and not _UNDO.search(said):
        kind = "реализация"
    elif _SELLER.search(said) and (_CHANGE.search(said) or orders and re.search(r"\bprod\w* [a-z]{4}", said)) and not (not orders and _TO_1C.search(said)):
        kind = "продавец"
    elif len(orders) > 1 and _MOVE.search(said) and (re.search(_MONEY, said) or amounts(text) or _CANCEL.search(said) or re.search(r"\bsum+a", said)):
        kind = "перенос"
    elif len(orders) == 1 and _MOVE.search(said) and _NEWER.search(said) and re.search(_MONEY, said) and not _ASKS.search(said) and not _UNDO.search(said):
        kind = "перенос"
    elif _CLOSE.search(said) and (orders or _CLOSE_IT.search(said)) and not re.search(r"\bkas|\bsmen|\bdokon|\bmagaz", said) and not _ASKS.search(said):
        kind = "закрыть"
    elif _CANCEL.search(said) and (orders or re.search(_FIX, said)):
        kind = "отмена"
    elif re.search(_MONEY, said) and _UNSEEN.search(said) and not _ASKS.search(said):
        kind = "оплата"
    elif orders and amounts(text) and _PRICE.search(said) and not _GRAPH.search(said):
        kind = "цена"
    elif orders and (re.search(_MONEY, said) or re.search(r"keshb[ei]k|\bpul", said)) and _PAYIN.search(said) and not _TERMS.search(said) and not _DELIVERY.search(said):
        kind = "внести"
    elif _DEAL.search(said) and (_CHANGE.search(said) or _FIX.search(said)) and not _ASKS.search(said):
        kind = "договор"
    elif orders and _MOVE.search(said) and not _TERMS.search(said):
        kind, guess = "продавец", True
    elif orders and _CONTRACT.search(said) and _FIX.search(said):
        kind = "договор"
    elif imeis and _WHERE.search(said):
        kind = "найти"
    elif _TERMS.search(said) and (_FIX.search(said) or _MAKE.search(said) or _MOVE.search(said) or re.search(r"\bolib|\bbolsin|\bkoy|\b(?:boli|chiki)\w* ?ker", said)) and not re.search(r"\bz[ao]ya[vf]k", said):
        kind = "договор"
    elif orders and re.search(_MONEY, said) and (amounts(text) or _THOUSANDS.search(text) or _BY_CARD.search(said)) and not _ASKS.search(said) and not _DELIVERY.search(said):
        kind = "внести"  # «MA-26/…, 592.000 карта толов болди»: сообщают об оплате, чтобы её провели
    elif not orders and is_plea(said) and _PAY_IT.search(said) and not _ASKS.search(said):
        kind = "внести"  # «пулини киритиб куйила»: на какой договор, сказано раньше или видно на снимке
    elif orders and _CENTS.search(text) and _LEFT.search(said):
        kind = "закрыть"
    elif asked := other(said):
        kind = {"неясно": "уточнить"}.get(asked, asked)
        if orders and asked in ("пришла", "найти"):
            kind = ""  # «ON-26/… тўлов тушдими», «ни ким сотган»: номер есть, это обычный вопрос, бот ответит из 1С
        if asked == "неясно" and orders and amounts(text):
            kind = "договор"
        elif asked == "неясно" and orders and _MAKE.search(said):
            kind, guess = "продавец", True
    elif orders and _MAKE.search(said):  # «номер, 37 млн килиб беринг»: сумма; «номер, имя, килиб беринг»: продавец
        if amounts(text):
            kind = "договор" if _GRAPH.search(said) else "цена"
        else:
            kind, guess = ("договор", False) if re.search(r"\b(?:mln|naht)\b", said) else ("продавец", True)
    elif orders and re.search(r"togir|togil|ispravit|ozgart", said):
        kind = "уточнить"
    return Wish(kind, orders, said, amounts(text), imeis, text, guess) if kind else None


def _place(word: str) -> bool:
    """«сайрамдан», «куйлюга»: магазин, а не человек."""
    return any(stem in _PLACES for stem in stems(word))


def by_order(text: str) -> dict[str, str]:
    """{заказ: что написано после него до следующего}: «ON-26/1 Каримов, ON-26/2 Рахимова». Пусто, если заказ один."""
    found, last = {}, ""
    for line in re.split(r"[\n,;]+", text):
        numbers = find_orders(line)
        if len(numbers) > 1:
            return {}
        last = numbers[0] if numbers else last
        if last:
            found[last] = f"{found.get(last, '')} {plain(line)}"
    return found if len(found) > 1 else {}


def small(left: Decimal, currency: str) -> bool:
    return abs(left) <= CLOSE_LIMIT.get(currency, CLOSE_LIMIT_SUM)


class Fixes:
    def __init__(self, onec, names: Names, today: date) -> None:
        self.onec, self.names, self.today = onec, names, today

    def solve(self, wish: Wish, person: Person | None = None, sender: str = "") -> Solution:
        found = self._solve(wish, person, sender)
        if wish.error:
            state = "решено" if wish.error == "занят" and wish.kind == "выйти" else "человек"
            found = replace(found, state=state, lines=[("err_" + {"права": "rights", "занят": "busy", "икпу": "ikpu", "маркировка": "mark", "не проводится": "post", "остаток": "stock", "связь": "link"}[wish.error], {}),
                                                       *[line for line in found.lines if line[0] != "need_order"]])
        if wish.photo:  # распознавание могло ошибиться: сказать, какой номер прочитан, решать человеку
            found = replace(found, state="человек" if found.state != "вопрос" else "вопрос", lines=[("fix_photo", {"order": wish.photo}), *found.lines])
        return found

    def _solve(self, wish: Wish, person: Person | None = None, sender: str = "") -> Solution:
        topic = TOPICS.get(wish.kind, "другое")
        if wish.kind in FREE and not (wish.kind == "цена" and wish.orders):
            return self._free(wish, person, topic)
        if not wish.orders:
            return Solution("вопрос", topic, [("need_order", {})])
        if wish.kind == "перенос" and len(wish.orders) <= 2:
            state, lines = self._move(wish)
            return Solution(state, topic, lines)
        make = {"продавец": self._seller, "закрыть": self._close, "реализация": self._realize, "оплата": self._payment, "внести": self._payment, "пришла": self._payment, "цена": self._price, "отмена": self._cancel, "доставка": self._ride, "договор": self._terms}.get(wish.kind)
        new = self._new_seller(wish, person) if wish.kind == "продавец" else {}
        each = self._own_sellers(wish) if wish.kind == "продавец" and len(new) != 1 else {}
        parts = []
        for number in wish.orders[:5]:
            deal = self.onec.deal(number)
            if deal is None:
                parts.append(("вопрос", [("no_order", {"order": number})]))
            elif make == self._seller:
                parts.append(make(deal, each.get(number, new), wish))
            elif make:
                parts.append(make(deal, wish))
            else:
                vague = wish.kind == "уточнить" and len(set(tokens(wish.text)) - _PLACES) <= 2  # «шуни тогирлаб беринг», а что?
                parts.append(("вопрос", self._state(deal) + [("ask_what", {})]) if vague else ("человек", self._state(deal)))
            if deal and wish.kind in ("продавец", "реализация") and wish.amounts and _PRICE.search(wish.text) and not _GRAPH.search(wish.text):
                parts.append(self._price(deal, wish))  # «цену 13 000 и продавца такого-то»: две просьбы в одной
        lines: list[tuple[str, dict]] = []
        for _, part in parts:
            lines += [line for line in part if line not in lines]
        return Solution(max((state for state, _ in parts), key=STATES.index), topic, lines)

    # ── просьбы без договора: их узнаёт asks.py ──
    def _free(self, wish: Wish, person: Person | None, topic: str) -> Solution:
        if wish.kind == "заявка":
            usd = re.search(r"(?<!\d)(\d{2,5}) ?\$|\$ ?(\d{2,5})", wish.text)
            sums = [f"{next(filter(None, usd.groups()))} USD"] if usd else [f"{x:,.0f} UZS".replace(",", " ") for x in wish.amounts[:4]]
            return Solution("человек", topic, [("fix_request", {"sums": ", ".join(sums)})]) if sums else \
                Solution("вопрос", topic, [("ask_request", {})])
        deals = [deal for number in wish.orders[:3] if (deal := self.onec.deal(number))]
        if wish.kind == "цена" and _COST.search(wish.text):
            return Solution("человек", topic, [("fix_cost", {})])  # себестоимость магазинам не показываем
        if wish.kind == "цена" and not asks_price(plain(wish.raw)):
            return Solution("вопрос", topic, [("need_order", {})])  # просят исправить цену или дать скидку: без номера заказа никак
        if wish.kind in ("товар", "цена", "найти"):
            return self._goods(wish, deals)
        if known := duties.answer(self.onec, wish.kind, plain(wish.raw), wish.raw, deals, self.today):
            return Solution(known[0], topic, known[1])
        if wish.kind == "приёмка" and not deals and any(self.names.is_model(w) for w in self._model_words(hide_orders(wish.raw))):
            goods = self._goods(wish, deals)  # «визитница Xiaomi чиқмаяпти, қабул қилганман»: показать, где товар
            if goods.state != "вопрос":
                return goods
        lines = [line for deal in deals for line in self._state(deal)]
        return Solution("человек", topic, lines)

    def _goods(self, wish: Wish, deals: list[Deal]) -> Solution:
        """Как калькулятор рассрочки: какой товар, сколько и на каком складе, цены по срокам."""
        topic = "склад"
        lines: list[tuple[str, dict]] = []
        for imei in wish.imeis[:3]:
            lines += [("fix_imei_sold", {"imei": imei, "doc": s.number, "date": f"{s.date:%d.%m.%Y}"}) for s in self.onec.sold_imei(imei)]
        found = {ref: name for deal in deals for ref, name, _ in deal.lines}
        if not found and not lines:
            words = self._model_words(hide_orders(wish.raw))
            found = self.names.products(words)[0] if any(self.names.is_model(w) for w in words) else {}
            found = {ref: name for ref, name in found.items() if "макет" not in name.lower()}
            if len(found) > 200:
                found = {}  # «samsung»: подошло слишком много
        stock = self.onec.stock(found) if found else {}
        if len(found) > 5:  # цветов много: только те, что есть на складах
            found = {ref: name for ref, name in found.items() if any(qty > 0 for qty in stock.get(name, {}).values())} or found
        if not lines and not 0 < len(found) <= 8:
            return Solution("вопрос", topic, [("need_item", {})] + ([("ask_model", {"names": "; ".join(sorted(found.values())[:6])})] if found else []))
        for ref, name in sorted(found.items(), key=lambda pair: pair[1])[:8]:
            places = [f"{place} {qty:g}" for place, qty in sorted(stock.get(name, {}).items()) if qty > 0]
            lines.append(("fix_real_where", {"name": name, "places": ", ".join(places[:6])}) if places else ("fix_no_stock", {"name": name}))
            if prices := self.onec.prices(ref):
                lines.append(("fix_prices", {"list": "; ".join(f"{kind.replace(' (UZS)', '')} {self._sum(price)}" for kind, price in prices)}))
        # Спросили цену: ответ готов. Просят, чтобы товар стал виден в программе: справка есть, но сделать должен человек
        return Solution("решено" if wish.kind == "цена" else "человек", topic, lines)

    def _model_words(self, text: str) -> list[str]:
        """Слова о товаре. Число сразу после них тоже модель: «iphone 17», «note 15». Но не «2 та» и не «3 dona»."""
        said, words = tokens(text), []
        for n, word in enumerate(said):
            if word in _NOT_GOODS:
                continue
            number = word.isdigit() and n and said[n - 1] in words and said[n + 1:n + 2] not in (["ta"], ["dona"], ["sht"])
            if number or self.names.is_product(word) or re.fullmatch(r"\d+/\d+(?:gb)?", word) or (
                    len(word) >= 4 and re.search("[a-z]", word) and re.search(r"\d", word)):
                words.append(word)
        return words

    # ── сменить цену ──
    def _price(self, deal: Deal, wish: Wish) -> tuple[str, list]:
        """Вид цены «Произвольная» и нужная цена в заказе и в реализации. Так сказал пользователь 27.12.2026."""
        number = deal.order.number
        sums = [x for x in wish.amounts if x != deal.order.total] or list(wish.amounts)
        if len(sums) != 1:
            return "человек", self._state(deal) + [("ask_price", {})]  # без суммы бот сам не переспрашивает: выглядело бы как обещание сменить цену
        ref = self._which(deal, wish)
        if not ref:
            return "вопрос", [("ask_item", {"order": number, "names": "; ".join(name for _, name, _ in deal.lines[:6])})]
        name = next(name for key, name, _ in deal.lines if key == ref)
        (old, kind), new = deal.prices[ref], sums[0]
        if _DISCOUNT.search(wish.text) and new < old / 2:  # «300 минг скидка»: назвали скидку, а не цену
            new = old - new
        sold = self.onec.sold_prices(deal.order).get(ref) if any(s.posted for s in deal.shipments) else None
        values = {"order": number, "name": name, "old": self._sum(old), "new": self._sum(new), "kind": kind or say("ru", "free_price")}
        if old == new and (sold is None or sold[0] == new):
            return "решено", [("fix_price_same", values)]
        lines = [("fix_price_sale" if old == new else "fix_price", {**values, "sold": self._sum(sold[0]) if sold else ""}), ("fix_price_how", values)]
        closed = [s for s in deal.shipments if s.posted and (s.date.year, s.date.month) != (self.today.year, self.today.month)]
        if closed:
            return "человек", lines + [("fix_price_old", {"date": f"{closed[-1].date:%d.%m.%Y}"})]
        return "план", lines

    @staticmethod
    def _which(deal: Deal, wish: Wish) -> str:
        """О каком товаре заказа речь. Подарки по 1 или 1000 сум не в счёт."""
        priced = [ref for ref, _, _ in deal.lines if ref in deal.prices]
        said = set(tokens(hide_orders(wish.raw)))
        named = {ref: len({w for w in tokens(name) if len(w) >= 3} & said) for ref, name, _ in deal.lines if ref in deal.prices}
        best = [ref for ref, n in named.items() if n and n == max(named.values())]
        main = [ref for ref in priced if deal.prices[ref][0] > 1000]
        return best[0] if len(best) == 1 else main[0] if not best and len(main) == 1 else priced[0] if len(priced) == 1 else ""

    @staticmethod
    def _sum(value: Decimal) -> str:
        return f"{value:,.2f}".replace(",", " ").replace(".", ",").removesuffix(",00")

    # ── сменить продавца ──
    def _own_sellers(self, wish: Wish) -> dict[str, dict[str, str]]:
        """У каждого заказа назван свой продавец. Если хоть у одного имя не ясно, лучше спросить."""
        found = {number: self._new_seller(Wish(wish.kind, (number,), text), None) for number, text in by_order(wish.raw).items()}
        return found if found and all(len(one) == 1 for one in found.values()) and set(found) >= set(wish.orders[:5]) else {}

    def _new_seller(self, wish: Wish, person: Person | None) -> dict[str, str]:
        found = self._named(wish, person)
        return {ref: name for ref, name in found.items() if tokens(name)[:1] not in (["kasa"], ["kasir"])}  # «Kassa Sayram» не человек

    def _named(self, wish: Wish, person: Person | None) -> dict[str, str]:
        said = tokens(wish.text)
        words = [word for word in said if not _place(word)]
        found, _ = self.names.seller(words, fuzzy=False)
        if not found and person and re.search(r"\b(?:nomimga|menga|manga|mani|mening)\b", wish.text):
            found, _ = self.names.seller(tokens(person.name), fuzzy=False)
        if not found:
            found, _ = self.names.seller([word for word in words if len(word) >= 5])
        if len(found) > 1:  # тёзки: сначала кто сейчас продаёт, потом магазин в скобках
            active = self.onec.active_sellers(self.today)
            found = {ref: name for ref, name in found.items() if ref in active} or found
        if len(found) > 1:
            here = {ref: name for ref, name in found.items() if set(tokens(name)) & set(said) & _PLACES}
            found = here or found
        return found

    def _seller(self, deal: Deal, new: dict[str, str], wish: Wish) -> tuple[str, list]:
        number = deal.order.number
        if not new:
            return ("человек", self._state(deal)) if wish.guess else ("вопрос", [("ask_seller", {"order": number})])
        if len(new) > 1:
            return "вопрос", [("ask_which", {"names": ", ".join(sorted(new.values())[:6])})]
        (ref, name), = new.items()
        done = [s for s in deal.shipments if s.posted]
        if not done:
            return "план", [("fix_seller_early", {"order": number, "new": name})]
        known, lines, state = self.names.sellers(), [], "решено"
        for sale in done:
            old = known.get(sale.seller_key, "?")
            values = {"order": number, "doc": sale.number, "date": f"{sale.date:%d.%m.%Y}", "old": old, "new": name}
            if sale.seller_key == ref:
                lines.append(("fix_seller_same", values))
            elif (sale.date.year, sale.date.month) != (self.today.year, self.today.month):
                lines.append(("fix_seller_old", values))
                state = "человек"
            else:
                lines.append(("fix_seller", values))
                state = max(state, "план", key=STATES.index)
        return state, lines

    # ── закрыть договор с копейками ──
    def _close(self, deal: Deal, wish: Wish) -> tuple[str, list]:
        order = deal.order
        debt = self.onec.debt(order, self.today)
        if debt is None:
            return "человек", [("no_debt_data", {"order": order.number, "date": f"{order.date:%d.%m.%Y}"})]
        values = {"order": order.number, "left": self._money(debt.remaining, order)}
        if debt.remaining == 0:
            return "человек", [("fix_close_zero", values)]  # просят закрыть, а долга нет: почему не закрыт, смотрит человек
        if debt.remaining > 0 and small(debt.remaining, order.currency):
            return "план", [("fix_close", values), ("fix_close_how", values)]
        return ("человек" if debt.remaining < 0 else "решено"), [("fix_close_over" if debt.remaining < 0 else "fix_close_big", values)]

    # ── реализация не проходит ──
    def _realize(self, deal: Deal, wish: Wish) -> tuple[str, list]:
        number = deal.order.number
        posted = [s for s in deal.shipments if s.posted]
        if posted:
            sale = posted[-1]
            return "решено", [("fix_real_done", {"order": number, "doc": sale.number, "date": f"{sale.date:%d.%m.%Y}"})]
        sold = [(imei, sale) for imei in wish.imeis for sale in self.onec.sold_imei(imei)]
        if sold:
            return "человек", [("fix_imei_sold", {"imei": imei, "doc": sale.number, "date": f"{sale.date:%d.%m.%Y}"}) for imei, sale in sold]
        if deal.shipments:
            return "план", [("fix_real_post", {"order": number, "doc": deal.shipments[-1].number})]
        if not deal.posted:
            return "план", [("fix_real_order", {"order": number})]
        items = {ref: name for ref, name, _ in deal.lines}
        stock = self.onec.stock(items)
        missing = [name for ref, name, qty in deal.lines if stock.get(name, {}).get(deal.warehouse, 0) < qty]
        if missing:
            lines = [("fix_real_stock", {"order": number, "store": deal.warehouse, "names": "; ".join(missing[:5])})]
            for name in missing[:5]:
                places = [place for place, qty in stock.get(name, {}).items() if qty > 0]
                if places:
                    lines.append(("fix_real_where", {"name": name, "places": ", ".join(sorted(places)[:6])}))
            return "человек", lines
        return "план", [("fix_real_make", {"order": number, "store": deal.warehouse})]

    # ── оплата не видна ──
    def _court(self, order: Order) -> tuple[str, list]:
        """Клиент платил через МИБ: в 1С такие деньги стоят отдельным поступлением, клиент назван в тексте платежа."""
        start, name = self.today - timedelta(days=COURT_DAYS), self.onec.client_name(order)
        receipts = self.onec.court_receipts(start)
        mine = [r for r in receipts if same_person(r.debtor, name)]
        if not mine:
            last = f"{receipts[-1].date:%d.%m.%Y}" if receipts else "-"
            return "человек", [("fix_court_none", {"order": order.number, "start": f"{start:%d.%m.%Y}", "last": last})]
        numbers = {o.ref: o.number for o in [order, *self.onec.orders_of(order.client_key, OTHER_ORDERS)]}
        lines, state = [], "решено"
        for r in mine[-3:]:
            values = {"order": order.number, "sum": self._money(r.amount, order, "UZS"), "date": f"{r.date:%d.%m.%Y}"}
            if order.ref in r.orders:
                lines.append(("fix_court_here", values))
            else:
                state = "человек"
                other = ", ".join(numbers.get(ref, "?") for ref in r.orders)
                lines.append(("fix_court_other", {**values, "other": other}) if other else ("fix_court_loose", values))
        return state, lines

    def _elsewhere(self, order: Order, amount: Decimal) -> list:
        """Такой оплаты в договоре нет: не попала ли она на другой договор этого же клиента."""
        lines = []
        for other in self.onec.orders_of(order.client_key, OTHER_ORDERS):
            if other.ref != order.ref:
                lines += [("fix_pay_other", {"sum": self._money(p.amount, other, p.currency), "date": f"{p.date:%d.%m.%Y}", "other": other.number})
                          for p in self.onec.payments(other) if abs(p.amount - amount) < 1 and (self.today - p.date).days <= OTHER_DAYS][-1:]
        return lines

    def _payment(self, deal: Deal, wish: Wish) -> tuple[str, list]:
        order = deal.order
        if _COURT.search(wish.text):
            return self._court(order)
        pays = self.onec.payments(order)
        if wish.amounts:
            lines, state = [], "решено"
            for amount in wish.amounts[:3]:
                hit = next((p for p in reversed(pays) if abs(p.amount - amount) < 1), None)
                if hit:
                    lines.append(("fix_pay_there", {"order": order.number, "sum": self._money(hit.amount, order, hit.currency),
                                                    "date": f"{hit.date:%d.%m.%Y}"}))
                else:
                    lines.append(("fix_pay_absent", {"order": order.number, "sum": self._money(amount, order, "")}))
                    lines += self._elsewhere(order, amount)
                    state = "человек"
            return state, lines + (self._last(order, pays) if state == "человек" else [])
        return "вопрос", self._last(order, pays) + [("ask_pay", {})]

    def _last(self, order: Order, pays) -> list:
        if not pays:
            return [("no_pays", {"order": order.number})]
        last = "; ".join(f"{p.date:%d.%m.%Y} {self._money(p.amount, order, p.currency)}" for p in pays[-3:])
        return [("fix_pay_last", {"order": order.number, "list": last})]

    # ── возврат и отмена: шесть разных дел под одним словом, см. returns.py ──
    def _cancel(self, deal: Deal, wish: Wish) -> tuple[str, list]:
        """Вопросы (ask_…) показывает человеку, сам их не задаёт: вопрос выглядел бы как обещание сделать."""
        what = job(wish.text, wish.amounts)
        if what in ("оплата", "деньги"):
            return self._money_back(deal, wish, what)
        order, sales = deal.order, [s for s in deal.shipments if s.posted]
        papers = self.onec.papers(order)
        paid = sum((-p.amount if p.back else p.amount for p in papers if p.posted), Decimal(0))
        money = [("ask_money", {"sum": self._money(paid, order)})] if paid > 0 else []
        if not sales and what == "доставка":
            return "человек", self._state(deal)
        if not sales:
            if not deal.posted:
                return "решено", [("fix_off_done", {"order": order.number})]
            return "человек" if money else "план", [("fix_off", {"order": order.number})] + money
        backs = self.onec.returned(order)
        if done := [doc for doc in backs if doc.posted]:
            return "решено", [("fix_ret_done", {"order": order.number, "doc": d.number, "date": f"{d.date:%d.%m.%Y}", "sum": self._money(d.total, order)}) for d in done]
        if backs:
            return "план", [("fix_ret_draft", {"order": order.number, "doc": backs[-1].number})]
        sale = sales[-1]
        values = {"order": order.number, "doc": sale.number, "date": f"{sale.date:%d.%m.%Y}"}
        if _ASKS.search(wish.text):
            return "решено", [("fix_ret_none", values)]  # «возврат бўлганми?»: спросили, а не попросили
        if len(sales) > 1:
            return "человек", [("ask_sale", {"order": order.number, "docs": ", ".join(f"№{s.number}" for s in sales)})]
        fee = sum((deal.prices[ref][0] * qty for ref, name, qty in deal.lines if is_delivery(name) and ref in deal.prices), Decimal(0))
        ride = {**values, "sum": self._money(fee, order), "left": self._money(order.total - fee, order)}
        if what == "доставка" and not fee:
            return "решено", [("fix_dlv_none", ride)]
        if fee and NOT_GONE.search(wish.text):
            old = (sale.date.year, sale.date.month) != (self.today.year, self.today.month)
            return ("человек" if old else "план"), [("fix_dlv_off", ride)] + ([("fix_price_old", values)] if old else [])
        if fee:
            return "человек", [("ask_dlv", ride)]
        names, only = "; ".join(name for _, name, _ in deal.lines[:5]), self._only(deal, wish)
        if only and only[0][0] == "fix_part_alien":
            return "человек", only
        asks = ([] if HERE.search(re.sub(r"\s+", " ", wish.text)) else [("ask_goods", values)]) + money + [line for line in only if line[0] == "ask_part"]
        what_back = [line for line in only if line[0] == "fix_ret_part"] or [("fix_ret", {**values, "names": names, "sum": self._money(order.total, order)})]
        lines = what_back + [("fix_ret_how", {"store": deal.warehouse or "?"})]
        return "человек" if asks else "план", lines + asks

    def _only(self, deal: Deal, wish: Wish) -> list:
        """Возвращают не всё: назвали IMEI части штук или один товар из нескольких. Пусто: возвращают всё."""
        order = {"order": deal.order.number}
        if wish.imeis:
            units = self.onec.sold_units(deal.order)
            if alien := [imei for imei in wish.imeis if units and imei not in units]:
                return [("fix_part_alien", {**order, "imei": ", ".join(alien)})]
            names = {ref: name for ref, name, _ in deal.lines}
            shown = "; ".join(f"{names.get(units[imei], '?')} (IMEI {imei})" for imei in wish.imeis if imei in units)
            return [("fix_ret_part", {**order, "names": shown})] if len(units) > len(wish.imeis) else []
        goods = {ref: name for ref, name, _ in deal.lines if not is_delivery(name) and deal.prices.get(ref, (Decimal(0),))[0] > 1000}  # подарки не в счёт
        said = set(tokens(hide_orders(wish.raw)))
        named = {ref: len({w for w in tokens(name) if len(w) >= 3} & said) for ref, name in goods.items()}
        best = [goods[ref] for ref, n in named.items() if n and n == max(named.values())]
        return [("ask_part", {**order, "names": "; ".join(best)})] if 0 < len(best) < len(goods) else []

    # ── перенести деньги с заказа на заказ, см. moves.py ──
    def _move(self, wish: Wish) -> tuple[str, list]:
        deals = {number: self.onec.deal(number) for number in wish.orders}
        if lost := [number for number, deal in deals.items() if deal is None]:
            return "вопрос", [("no_order", {"order": number}) for number in lost]
        live = {number: [p for p in self.onec.papers(deal.order) if p.posted and not p.back] for number, deal in deals.items()}
        if len(wish.orders) == 1:  # назвали только новый заказ: старый ищем у того же клиента, с деньгами и без товара
            new = wish.orders[0]
            old = [number for number in self._emptied(deals[new].order)]
            if len(old) != 1:
                return "человек", [("ask_move_from", {"order": new, "list": ", ".join(old) or "—"})]
            deals[old[0]] = self.onec.deal(old[0])
            live[old[0]] = [p for p in self.onec.papers(deals[old[0]].order) if p.posted and not p.back]
        only = [number for number in wish.orders if live[number]]
        ends = (old[0], new) if len(wish.orders) == 1 else way(wish.raw, plain) or ((only[0], next(n for n in wish.orders if n != only[0])) if len(only) == 1 else None)

        def shown(papers) -> str:
            return "; ".join(f"{p.date:%d.%m.%Y} {self._money(p.amount, order, '')}" for p in papers[-4:])

        if ends is None:
            return "человек", [("ask_move", {"a": wish.orders[0], "b": wish.orders[1]})]
        old, new = ends
        order, there, paid = deals[old].order, deals[new].order, live[old]
        values = {"old": old, "new": new}
        if not paid:
            return ("решено", [("fix_move_there", {**values, "list": shown(live[new])})]) if live[new] else ("человек", [("fix_move_none", values)])
        dead = not any(s.posted for s in deals[old].shipments) or any(doc.posted for doc in self.onec.returned(order))
        extra = Decimal(0) if wish.amounts or dead else -self.onec.owed(order)
        if len(wish.amounts) > 1:  # «425 000 тўлади, 225 000 шунга, 200 000 бунга»: что из этого переносить, решает человек
            return "человек", [("ask_move_sum", {**values, "list": shown(paid)})]
        chosen: list[tuple[Paper, Decimal]] = [(p, p.amount) for p in paid] if dead and not wish.amounts else []
        for want in wish.amounts or ((extra,) if extra > 0 else ()):
            same = [p for p in paid if abs(p.amount - want) < 1]
            bigger = [p for p in paid if p.amount > want]
            if not same and not bigger:
                return "человек", [("fix_pay_absent", {"order": old, "sum": self._money(want, order, "")}), ("fix_pay_last", {"order": old, "list": shown(paid)})]
            chosen.append((same[-1], same[-1].amount) if same else (bigger[-1], want))
        if not chosen:
            return "человек", [("ask_move_sum", {**values, "list": shown(paid)})]
        lines = [("fix_move" if part == p.amount else "fix_move_part", {**values, "sum": self._money(part, order), "date": f"{p.date:%d.%m.%Y}", "doc": p.number,
                  "all": self._money(p.amount, order, "")}) for p, part in chosen]
        stop = []
        if any((p.date.year, p.date.month) != (self.today.year, self.today.month) for p, _ in chosen):
            stop.append(("fix_move_old", {}))
        if order.client_key != there.client_key:
            stop.append(("fix_move_client", values))
        if order.currency != there.currency:
            stop.append(("fix_move_currency", values))
        return "человек" if stop else "план", lines + stop

    def _emptied(self, order) -> list[str]:
        """Другие заказы клиента, где деньги есть, а товара у клиента нет: возврат или реализации не было."""
        found = []
        for other_one in self.onec.orders_of(order.client_key):
            if other_one.number == order.number or not any(p.posted and not p.back for p in self.onec.papers(other_one)):
                continue
            deal = self.onec.deal(other_one.number)
            if deal and (not any(s.posted for s in deal.shipments) or any(doc.posted for doc in self.onec.returned(other_one))):
                found.append(other_one.number)
        return found

    # ── соглашение и график рассрочки, см. terms.py ──
    def _terms(self, deal: Deal, wish: Wish) -> tuple[str, list]:
        order = deal.order
        if _ADD.search(wish.text) and not re.search(r"\bd[ao]sta[vf]k|\bsum+a", wish.text):
            return self._add(deal, wish)
        count, each = usual(order.stages)
        ask = wanted(plain(hide_orders(wish.raw)), amounts(wish.raw), order.total, count)
        now = ("fix_terms_now", {"order": order.number, "name": deal.agreement or "?", "n": count, "each": self._money(each, order, ""), "total": self._money(order.total, order)})
        close = lambda a, b: abs(a - b) <= max(Decimal(1000), b / 500)
        lines, same = [], []
        if ask.agreement:
            fits = ask.agreement == deal.agreement
            same.append(fits)
            if not fits:
                lines.append(("fix_terms_agr", {"order": order.number, "old": deal.agreement or "?", "new": ask.agreement}))
        if ask.monthly:
            term = ask.months or count
            total = ask.first + ask.monthly * term
            fits = count in (term, term + 1) and close(each, ask.monthly) and (not ask.first or close(order.stages[0][1], ask.first))
            same.append(fits)
            if not fits:
                key = "fix_terms_first" if ask.first else "fix_terms_new"
                lines.append((key, {"order": order.number, "n": term, "each": self._money(ask.monthly, order, ""), "first": self._money(ask.first, order, ""), "total": self._money(total, order)}))
                if not close(total, order.total):
                    lines.append(("fix_terms_price", {"diff": self._money(abs(total - order.total), order), "way": "+" if total > order.total else "−"}))
        elif ask.total:
            fits = close(order.total, ask.total)
            same.append(fits)
            if not fits:
                lines.append(("fix_terms_total", {"order": order.number, "total": self._money(ask.total, order)}))
        if ask.day and len(order.stages) > 1:
            day = usual([(d, d.day) for d, _ in order.stages])[1]
            same.append(day == ask.day)
            if day != ask.day:
                lines.append(("fix_terms_day", {"order": order.number, "old": day, "new": ask.day}))
        if ask.start[0] and order.stages:
            first = order.stages[0][0]
            same.append((first.day, first.month) == ask.start)
            if not same[-1]:
                lines.append(("fix_terms_date", {"order": order.number, "old": f"{first:%d.%m.%Y}", "new": f"{ask.start[0]:02}.{ask.start[1]:02}"}))
        if not same and _CENTS.search(wish.raw):
            return self._close(deal, wish)  # «договорни тўғирлаб беринг, 0.7 центни»: просят закрыть копейки
        if not same:
            vague = _GRAPH.search(wish.text) and not wish.amounts and len(set(tokens(wish.text)) - _PLACES) <= 5
            return ("вопрос", [now, ("ask_terms", {})]) if vague else ("человек", [now, *self._state(deal)[1:]])
        return ("решено", [now, ("fix_terms_same", {"order": order.number})]) if all(same) else ("человек", [now, *lines])

    def _add(self, deal: Deal, wish: Wish) -> tuple[str, list]:
        """Добавить товар или подарок в заказ. В 1С подарок это строка с ценой 1000, вид цены «Произвольная»."""
        order, gift = deal.order, re.search(r"\bsov[gv]|\bpodar|\bgift|\bsovga", wish.text)
        words = self._model_words(hide_orders(wish.raw))
        found = self.names.products(words)[0] if words else {}
        presents = {ref: name for ref, name in found.items() if re.search(r"подар|gift", name, re.I)}
        found = presents if presents and (gift or len(found) > 3) else found
        if inside := [name for ref, name, _ in deal.lines if ref in found]:
            return "решено", [("fix_add_same", {"order": order.number, "name": inside[0]})]
        if not 0 < len(found) <= 3:
            some = "; ".join(sorted(found.values())[:6]) if len(found) <= 30 else ""
            return "вопрос", [("ask_add", {"order": order.number, "names": some or "—"})]
        stock = self.onec.stock(found)
        lines = []
        for ref, name in found.items():
            here = {place: qty for place, qty in stock.get(name, {}).items() if qty > 0}
            places = ", ".join(f"{place} {qty:g}" for place, qty in sorted(here.items(), key=lambda pair: pair[0] != deal.warehouse)[:4])
            lines.append(("fix_add_gift" if ref in presents else "fix_add", {"order": order.number, "name": name, "places": places or "нет нигде"}))
        return "человек", lines

    def _ride(self, deal: Deal, wish: Wish) -> tuple[str, list]:
        """«Доставка пулини ўчириб беринг» без слова «возврат». Остальное про доставку решает человек."""
        return self._cancel(deal, wish) if job(wish.text) == "доставка" else ("человек", self._state(deal))

    def _money_back(self, deal: Deal, wish: Wish, what: str) -> tuple[str, list]:
        """«Оплата»: провели по ошибке, отменить документ. «Деньги»: клиент заплатил лишнее, отдать обратно."""
        order, papers = deal.order, self.onec.papers(deal.order)
        came = [p for p in papers if not p.back]
        fits = [p for p in came if not wish.amounts or any(abs(p.amount - x) < 1 for x in wish.amounts)]

        def about(paper: Paper) -> dict:
            return {"order": order.number, "sum": self._money(paper.amount, order, ""), "date": f"{paper.date:%d.%m.%Y}", "doc": paper.number}

        given = [p for p in papers if p.back and p.posted and any(abs(p.amount - x) < 1 for x in wish.amounts)]
        if what == "деньги" and given:
            return "решено", [("fix_back_done", about(given[-1]))]
        live = [p for p in fits if p.posted]
        if what == "оплата" and fits and not live:
            return "решено", [("fix_unpay_done", about(fits[-1]))]
        if not live:
            missing = [line for x in wish.amounts[:3] for line in self._elsewhere(order, x)]
            said = {"order": order.number, "sum": ", ".join(self._money(x, order, "") for x in wish.amounts[:3])}
            return "человек", [("fix_pay_absent", said) if wish.amounts else ("no_pays", said)] + missing
        if len(live) > 1 and not (wish.amounts and len({p.amount for p in live}) == 1 and what == "деньги"):
            shown = "; ".join(f"{p.date:%d.%m.%Y} {self._money(p.amount, order, '')}" for p in live[-6:])
            return "человек", [("ask_unpay" if what == "оплата" else "ask_back", {"order": order.number, "list": shown})]
        last = live[-1]
        if what == "деньги":
            return "человек", [("fix_back", about(last))]  # настоящие деньги клиенту отдаёт человек
        old = (last.date.year, last.date.month) != (self.today.year, self.today.month)
        return "человек" if old else "план", [("fix_unpay", about(last))]

    # ── остальное решает человек, но с готовой справкой ──
    def _state(self, deal: Deal) -> list:
        known, order = self.names.sellers(), deal.order
        sales = "; ".join(f"№{s.number} {s.date:%d.%m.%Y}, {known.get(s.seller_key, '?')}" for s in deal.shipments if s.posted)
        lines = [("fix_state", {"order": order.number, "total": self._money(order.total, order), "store": deal.warehouse or "?"})]
        lines.append(("fix_state_sale", {"sales": sales}) if sales else ("fix_state_none", {}))
        debt = self.onec.debt(order, self.today)
        return lines + ([("fix_state_left", {"left": self._money(debt.remaining, order)})] if debt else [])

    @staticmethod
    def _money(value: Decimal, order: Order, currency: str | None = None) -> str:
        text = f"{value:,.2f}".replace(",", " ").replace(".", ",").removesuffix(",00")
        return f"{text} {order.currency if currency is None else currency}".strip()
