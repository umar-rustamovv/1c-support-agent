"""Что ещё сотрудники спрашивают у 1С: карточка заказа, заказы клиента, остатки, закупки, курс. Только чтение.

Объекты и поля взяты из работающих проектов: связи заказа из 1c-main (alifshop_odata.py), остатки и продажи из
«finance application» (sync.py), закупки и курс из «склад бот» (purchases.py).
"""
from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

from . import clock
from .onec import EMPTY_REF, ORDERS, DemoOneC, OneC, OneCError, Order, _amount, _day, _literal
from .words import tokens

SHIPMENTS = "Document_РеализацияТоваровУслуг"
RETURNS = "Document_ВозвратТоваровОтКлиента"
ACQUIRING = "Document_ОперацияПоПлатежнойКарте"
PURCHASES = "Document_ПриобретениеТоваровУслуг"
TRANSFERS, INTAKES, TAKES = "Document_ПеремещениеТоваров", "Document_ПриходныйОрдерНаТовары", "Document_ВыемкаДенежныхСредствИзКассыККМ"
PAPERS = (ACQUIRING, "Document_ПриходныйКассовыйОрдер", "Document_РасходныйКассовыйОрдер")  # чем оплачивают заказ и возвращают деньги
SETTLED = "AccumulationRegister_РасчетыСКлиентами_RecordType"
ITEMS = "Catalog_Номенклатура"
CLIENTS = "Catalog_Контрагенты"
PRICES = "InformationRegister_ЦеныНоменклатуры_RecordType"
PRICE_KINDS = "Catalog_ВидыЦен"
_ON_SHOW = re.compile(r"^(?:Розничная цена \(UZS\)|\d+ месяц[а-я]*(?: предоплата \d+%)?)$")  # что показывает калькулятор рассрочки
PRICE_DAYS = 60  # вид цены, который столько не обновляли, а другие обновляли, уже не действует
RECEIPTS = "Document_ПоступлениеБезналичныхДенежныхСредств"
_DEBTOR = re.compile(r"(?i)(?:карздор|қарздор|qarzdor|karzdor|должник)\s+([^(\d]{5,90}?)\s*(?:\(|СТИР|ПИНФЛ|ИНН|дан\b|$)")
STOCK_KEYS = "Catalog_КлючиАналитикиУчетаНоменклатуры"
SALES = "AccumulationRegister_ВыручкаИСебестоимостьПродаж_RecordType"
USERS = "Catalog_Пользователи"
STOCK_SECONDS = 600  # остатки всей базы читаются одним запросом, держим 10 минут
SALES_SECONDS = 300
PAGE = 4000


class TooMany(OneCError):
    """Под запрос подходит слишком много, нужно уточнить."""


@dataclass(frozen=True)
class Line:
    name: str
    qty: Decimal
    price: Decimal = Decimal(0)


@dataclass(frozen=True)
class Doc:
    number: str
    date: date
    total: Decimal
    posted: bool


@dataclass
class Card:
    order: Order
    posted: bool
    client: str
    agreement: str
    warehouse: str
    lines: list[Line]
    # None: 1С не дала прочитать этот вид документов, говорить «нет» нельзя
    shipments: list[Doc] | None = None
    returns: list[Doc] | None = None
    acquiring: list[Doc] | None = None
    sellers: list[str] | None = None


@dataclass(frozen=True)
class Sale:
    number: str
    date: date
    posted: bool
    seller_key: str


@dataclass
class Deal:
    """Заказ и его реализации: всё, что нужно, чтобы проверить просьбу."""
    order: Order
    posted: bool
    status: str
    warehouse: str
    lines: list[tuple[str, str, Decimal]]  # ссылка, название, количество
    shipments: list[Sale]
    prices: dict[str, tuple[Decimal, str]] = field(default_factory=dict)  # {ссылка товара: цена, вид цены}; пустой вид это «Произвольная»
    agreement: str = ""  # соглашение: «12 месяцев», «Alifshop Marketplace», ...


@dataclass(frozen=True)
class Transfer:
    """Перемещение между складами. taken: есть проведённый приходный ордер, товар принят."""
    number: str
    date: date
    posted: bool
    source: str
    target: str
    goods: tuple[str, ...]
    taken: bool


@dataclass(frozen=True)
class Paper:
    """Документ оплаты по заказу."""
    entity: str
    ref: str
    number: str
    date: date
    amount: Decimal
    posted: bool
    back: bool  # деньги вернули клиенту


@dataclass(frozen=True)
class Receipt:
    """Деньги от МИБ за должника."""
    date: date
    amount: Decimal
    debtor: str
    orders: tuple[str, ...] = ()  # ссылки заказов, на которые деньги разнесли


@dataclass(frozen=True)
class Purchase:
    doc: Doc
    supplier: str
    currency: str
    comment: str
    lines: list[Line] = field(default_factory=list)


@dataclass
class Sold:
    qty: Decimal = Decimal(0)
    total: Decimal = Decimal(0)  # выручка в этом регистре в долларах
    orders: set[str] = field(default_factory=set)


_LAT_CYR = (("o'", "ў"), ("g'", "ғ"), ("sh", "ш"), ("ch", "ч"), ("yo", "ё"), ("yu", "ю"), ("ya", "я"),
            *zip("abvgdeziyklmnoprstufhjxqwc", "абвгдезийклмнопрстуфхжхквк"))
_CYR_LAT = str.maketrans(dict(zip("абвгдезийклмнопрстуфыэўқғҳжхц", "abvgdeziyklmnoprstufieoqghjxs"))
                         | {"ё": "yo", "ч": "ch", "ш": "sh", "щ": "sh", "ю": "yu", "я": "ya", "ъ": "", "ь": ""})
_ENDINGS = ("нинг", "ники", "дан", "га", "да", "ни", "ом", "ем", "ой", "ым", "а", "у", "ы", "и", "е", "я", "ю",
            "ning", "niki", "dan", "ga", "da", "ni", "a", "u", "i")


def _spellings(word: str) -> list[str]:
    """Как имя может быть записано в 1С: без падежного окончания, латиницей и кириллицей."""
    word = re.sub("[`ʻʼ‘’]", "'", word.lower())
    word = min((word[:-len(e)] for e in _ENDINGS if word.endswith(e) and len(word) - len(e) >= 4), key=len, default=word)
    if re.search("[а-яёўқғҳ]", word):
        latin = word.translate(_CYR_LAT)
        return list(dict.fromkeys([word, latin, latin.replace("x", "h")]))
    cyrillic = word
    for a, b in _LAT_CYR:
        cyrillic = cyrillic.replace(a, b)
    return list(dict.fromkeys([word, cyrillic]))


def _like(name: str, words) -> str:
    words = [word for word in words if tokens(word)]
    if not any(len(tokens(word)[0]) >= 3 for word in words):
        raise TooMany("Запрос слишком короткий")
    return " and ".join("(" + " or ".join(f"substringof({_literal(s)}, {name})" for s in _spellings(word)) + ")"
                        for word in words[:4])


def _by_key(name: str, keys) -> str:
    return "(" + " or ".join(f"{name} eq guid'{key}'" for key in keys) + ")"


class StaffOneC(OneC):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._stock: dict[str, Decimal] = {}
        self._stock_at = 0.0
        self._kinds: dict[str, str] = {}
        self._stock_lock = threading.Lock()
        self._sales: dict[tuple[date, date], tuple[float, list[dict]]] = {}

    def names(self, entity: str, keys) -> dict[str, str]:
        need = sorted({key for key in keys if key and key != EMPTY_REF})
        found: dict[str, str] = {}
        for start in range(0, len(need), 20):
            rows = self.get(entity, select="Ref_Key,Description", filter=_by_key("Ref_Key", need[start:start + 20]))
            found |= {row["Ref_Key"]: str(row.get("Description") or "").strip() for row in rows}
        return found

    def _catalog(self, entity: str, condition: str) -> dict[str, str]:
        """Весь справочник страницами. Порядок по Ref_Key обязателен, иначе 1С повторяет и теряет строки."""
        found: dict[str, str] = {}
        while True:
            rows = self.get(entity, select="Ref_Key,Description", filter=condition, orderby="Ref_Key",
                            top=PAGE, skip=len(found))
            found |= {row["Ref_Key"]: str(row.get("Description") or "").strip() for row in rows}
            if len(rows) < PAGE:
                return found

    def sellers(self) -> dict[str, str]:
        return self._catalog(USERS, "DeletionMark eq false")

    def products(self) -> dict[str, str]:
        return self._catalog(ITEMS, "IsFolder eq false and DeletionMark eq false")

    def _name(self, entity: str, key: str | None) -> str:
        return self.names(entity, [key]).get(key or "", "")

    def _docs(self, entity: str, condition: str) -> list[Doc]:
        rows = self.get(entity, select="Ref_Key,Number,Date,Posted,СуммаДокумента",
                        filter=f"{condition} and DeletionMark eq false")
        return [Doc(str(r["Number"]).strip(), _day(r["Date"]), _amount(r.get("СуммаДокумента")), bool(r["Posted"]))
                for r in rows]

    # ── заказы ──
    def card(self, number: str) -> Card | None:
        rows = self.get(ORDERS, top=2, filter=f"Number eq {_literal(number)} and DeletionMark eq false")
        if len(rows) != 1:
            return None
        row = rows[0]
        order = self._order(row)
        lines = [line for line in row.get("Товары") or [] if not line.get("Отменено")]
        names = self.names(ITEMS, [line.get("Номенклатура_Key") for line in lines])
        card = Card(order, bool(row["Posted"]), self._name(CLIENTS, row.get("Контрагент_Key")),
                    self._name("Catalog_СоглашенияСКлиентами", row.get("Соглашение_Key")),
                    self._name("Catalog_Склады", row.get("Склад_Key")),
                    [Line(names.get(line.get("Номенклатура_Key"), "товар без названия"), _amount(line.get("Количество")),
                          _amount(line.get("Цена"))) for line in lines])

        link = f"cast(guid'{order.ref}', '{ORDERS}')"
        try:
            sales = self.get(SHIPMENTS, select="Ref_Key,Number,Date,Posted,СуммаДокумента",
                             filter=f"ЗаказКлиента eq {link} and DeletionMark eq false")
            card.shipments = [Doc(str(r["Number"]).strip(), _day(r["Date"]), _amount(r.get("СуммаДокумента")),
                                  bool(r["Posted"])) for r in sales]
            card.returns = [doc for sale in sales for doc in self._docs(
                RETURNS, f"ДокументРеализации eq cast(guid'{sale['Ref_Key']}', '{SHIPMENTS}')")]
        except OneCError:
            pass
        try:
            rows = self.get(SALES, select="Менеджер_Key", filter=f"Active eq true and ЗаказКлиента eq {link}")
            card.sellers = sorted(set(self.names(USERS, [r.get("Менеджер_Key") for r in rows]).values()))
        except OneCError:
            pass
        try:
            parents = {r["Ref_Key"] for r in self.get(f"{ACQUIRING}_РасшифровкаПлатежа", select="Ref_Key",
                                                      filter=f"Заказ eq {link}")}
            card.acquiring = self._docs(ACQUIRING, _by_key("Ref_Key", sorted(parents))) if parents else []
        except OneCError:
            pass
        return card

    def _sales_by(self, condition: str) -> list[Sale]:
        rows = self.get(SHIPMENTS, select="Ref_Key,Number,Date,Posted,Менеджер_Key", filter=f"{condition} and DeletionMark eq false")
        return sorted((Sale(str(r["Number"]).strip(), _day(r["Date"]), bool(r["Posted"]), r.get("Менеджер_Key") or EMPTY_REF)
                       for r in rows), key=lambda sale: sale.date)

    def deal(self, number: str) -> Deal | None:
        rows = self.get(ORDERS, top=2, filter=f"Number eq {_literal(number)} and DeletionMark eq false")
        if len(rows) != 1:
            return None
        row = rows[0]
        order = self._order(row)
        lines = [line for line in row.get("Товары") or [] if not line.get("Отменено")]
        names = self.names(ITEMS, [line.get("Номенклатура_Key") for line in lines])
        return Deal(order, bool(row["Posted"]), str(row.get("Статус") or ""), self._name("Catalog_Склады", row.get("Склад_Key")),
                    [(line["Номенклатура_Key"], names.get(line["Номенклатура_Key"], "?"), _amount(line.get("Количество"))) for line in lines],
                    self._sales_by(f"ЗаказКлиента eq cast(guid'{order.ref}', '{ORDERS}')"), self._line_prices(lines),
                    self._name("Catalog_СоглашенияСКлиентами", row.get("Соглашение_Key")))

    def _line_prices(self, lines: list[dict]) -> dict[str, tuple[Decimal, str]]:
        kinds = self._price_kinds() if any((line.get("ВидЦены_Key") or EMPTY_REF) != EMPTY_REF for line in lines) else {}
        return {line["Номенклатура_Key"]: (_amount(line.get("Цена")), kinds.get(line.get("ВидЦены_Key"), "")) for line in lines}

    def _price_kinds(self) -> dict[str, str]:
        if not self._kinds:
            self._kinds = {r["Ref_Key"]: str(r["Description"]).strip() for r in self.get(PRICE_KINDS, select="Ref_Key,Description")}
        return self._kinds

    def sold_prices(self, order: Order) -> dict[str, tuple[Decimal, str]]:
        """Цены в проведённых реализациях заказа. Бывает, что в заказе цену сменили, а в реализации забыли."""
        rows = self.get(SHIPMENTS, filter=f"ЗаказКлиента eq cast(guid'{order.ref}', '{ORDERS}') and Posted eq true and DeletionMark eq false",
                        select="Ref_Key,Товары")
        return self._line_prices([line for row in rows for line in row.get("Товары") or []])

    def prices(self, item: str) -> list[tuple[str, Decimal]]:
        """[(вид цены, цена в сумах)]: розница и рассрочка, как в калькуляторе."""
        rows = self.get(PRICES, filter=f"Номенклатура_Key eq guid'{item}'", select="Period,Цена,ВидЦены_Key,Active")
        last: dict[str, dict] = {}
        for row in sorted((r for r in rows if r.get("Active", True)), key=lambda r: r["Period"]):
            last[row["ВидЦены_Key"]] = row
        kinds = self._price_kinds()
        shown = [(kinds.get(key, ""), _day(row["Period"]), _amount(row["Цена"])) for key, row in last.items() if _ON_SHOW.match(kinds.get(key, ""))]
        newest = max((day for _, day, _ in shown), default=None)
        fresh = [(name, price) for name, day, price in shown if price > 0 and (newest - day).days <= PRICE_DAYS]
        return sorted(fresh, key=lambda pair: (int(m[0]) if (m := re.match(r"\d+", pair[0])) else 0, pair[1]))

    def sold_imei(self, imei: str) -> list[Sale]:
        """Проведённые реализации с этим IMEI."""
        found = sorted({r["Ref_Key"] for r in self.get(f"{SHIPMENTS}_ИмейКоды", select="Ref_Key", filter=f"Имей eq {_literal(imei)}")})
        return [sale for sale in self._sales_by(_by_key("Ref_Key", found[:10])) if sale.posted] if found else []

    def transfer(self, number: str, since: date) -> Transfer | None:
        """Перемещение по номеру. Номера каждый год начинаются заново, поэтому только свежее."""
        rows = self.get(TRANSFERS, top=1, orderby="Date desc", filter=f"Number eq {_literal(number)} and DeletionMark eq false and Date ge datetime'{since:%Y-%m-%d}T00:00:00'")
        if not rows:
            return None
        row = rows[0]
        names = self.names(ITEMS, [line["Номенклатура_Key"] for line in row["Товары"][:6]])
        orders = self.get(INTAKES, select="Posted", filter=f"Распоряжение eq cast(guid'{row['Ref_Key']}', '{TRANSFERS}') and DeletionMark eq false")
        return Transfer(number, _day(row["Date"]), bool(row["Posted"]), self._name("Catalog_Склады", row["СкладОтправитель_Key"]), self._name("Catalog_Склады", row["СкладПолучатель_Key"]),
                        tuple(f"{names.get(line['Номенклатура_Key'], '?')} {_amount(line['Количество']):g} шт." for line in row["Товары"][:6]), any(o["Posted"] for o in orders))

    def return_taken(self, order: Order) -> bool | None:
        """Принят ли на склад товар по возврату заказа. None: возврата нет."""
        rows = self.get(RETURNS, select="Ref_Key", filter=f"ДокументРеализации eq cast(guid'{ref}', '{SHIPMENTS}') and Posted eq true") if (ref := next(
            (r["Ref_Key"] for r in self.get(SHIPMENTS, select="Ref_Key", filter=f"ЗаказКлиента eq cast(guid'{order.ref}', '{ORDERS}') and Posted eq true")), "")) else []
        if not rows:
            return None
        return any(o["Posted"] for o in self.get(INTAKES, select="Posted", filter=f"Распоряжение eq cast(guid'{rows[0]['Ref_Key']}', '{RETURNS}') and DeletionMark eq false"))

    def marking(self, code: str) -> list[tuple[str, str, date]]:
        """Где в 1С стоит код маркировки: [(вид, номер, дата)], новые первыми."""
        found = []
        for what, entity in (("продажа", SHIPMENTS), ("возврат", RETURNS), ("перемещение", TRANSFERS), ("закупка", PURCHASES), ("заказ", ORDERS)):
            refs = {r["Ref_Key"] for r in self.get(f"{entity}_Маркировки", select="Ref_Key", top=5, filter=f"startswith(Маркировка, {_literal(code)})")}
            if refs:
                rows = self.get(entity, select="Number,Date,Posted", filter=_by_key("Ref_Key", sorted(refs)))
                found += [(what, str(r["Number"]).strip(), _day(r["Date"])) for r in rows if r["Posted"]]
        return sorted(found, key=lambda one: one[2], reverse=True)

    def cash_takes(self, since: date) -> list[tuple[str, date, Decimal]]:
        """Проведённые выемки: [(касса, день, сумма)], новые первыми."""
        rows = self.get(TAKES, top=60, orderby="Date desc", select="Date,КассаККМ_Key,СуммаДокумента", filter=f"Posted eq true and Date ge datetime'{since:%Y-%m-%d}T00:00:00'")
        return [(self._name("Catalog_КассыККМ", r["КассаККМ_Key"]), _day(r["Date"]), _amount(r["СуммаДокумента"])) for r in rows]

    def returned(self, order: Order) -> list[Doc]:
        """Возвраты по реализациям заказа, и непроведённые тоже."""
        sales = self.get(SHIPMENTS, select="Ref_Key", filter=f"ЗаказКлиента eq cast(guid'{order.ref}', '{ORDERS}') and DeletionMark eq false")
        return [doc for sale in sales for doc in self._docs(RETURNS, f"ДокументРеализации eq cast(guid'{sale['Ref_Key']}', '{SHIPMENTS}')")]

    def sold_units(self, order: Order) -> dict[str, str]:
        """{IMEI: ссылка товара} в проведённых реализациях заказа."""
        rows = self.get(SHIPMENTS, select="Ref_Key,ИмейКоды", filter=f"ЗаказКлиента eq cast(guid'{order.ref}', '{ORDERS}') and Posted eq true and DeletionMark eq false")
        return {unit["Имей"]: unit["Номенклатура_Key"] for row in rows for unit in row.get("ИмейКоды") or []}

    def papers(self, order: Order) -> list[Paper]:
        """Оплаты заказа документами: карта, касса, выдача обратно. Непроведённая оплата значит, что её отменили."""
        found = []
        for entity in PAPERS:
            parents = sorted({r["Ref_Key"] for r in self.get(f"{entity}_РасшифровкаПлатежа", select="Ref_Key",
                                                             filter=f"Заказ eq cast(guid'{order.ref}', '{ORDERS}')")})
            for start in range(0, len(parents), 20):
                rows = self.get(entity, select="Ref_Key,Number,Date,Posted,СуммаДокумента,ХозяйственнаяОперация",
                                filter=f"{_by_key('Ref_Key', parents[start:start + 20])} and DeletionMark eq false")
                found += [Paper(entity, r["Ref_Key"], str(r["Number"]).strip(), _day(r["Date"]), _amount(r["СуммаДокумента"]), bool(r["Posted"]),
                                r["ХозяйственнаяОперация"] == "ВозвратОплатыКлиенту") for r in rows]
        return sorted(found, key=lambda paper: paper.date)

    def owed(self, order: Order) -> Decimal:
        """Сколько клиент должен по заказу прямо сейчас, по расчётам с клиентами. Минус: он переплатил."""
        rows = self.get(SETTLED, filter=f"ЗаказКлиента eq cast(guid'{order.ref}', '{ORDERS}') and Active eq true", select="RecordType,Сумма")
        return sum((_amount(r["Сумма"]) * (1 if r["RecordType"] == "Receipt" else -1) for r in rows), Decimal(0))

    def client_name(self, order: Order) -> str:
        return self._name(CLIENTS, order.client_key)

    def court_receipts(self, start: date) -> list[Receipt]:
        """Поступления от МИБ (взыскано через исполнителей). Должник назван только в назначении платежа."""
        rows = self.get(RECEIPTS, select="Date,СуммаДокумента,НазначениеПлатежа,РасшифровкаПлатежа",
                        filter=f"Date ge datetime'{start:%Y-%m-%d}T00:00:00' and Posted eq true and DeletionMark eq false")
        found = []
        for row in rows:
            debtor = _DEBTOR.search(str(row.get("НазначениеПлатежа") or ""))
            if debtor:
                linked = {part.get("Заказ") for part in row.get("РасшифровкаПлатежа") or []} - {None, "", EMPTY_REF}
                found.append(Receipt(_day(row["Date"]), _amount(row["СуммаДокумента"]), debtor[1].strip(), tuple(sorted(linked))))
        return sorted(found, key=lambda receipt: receipt.date)

    def client_orders(self, words) -> dict[str, list[Order]]:
        """{клиент: его последние заказы} по словам из имени."""
        rows = self.get(CLIENTS, select="Ref_Key,Description", top=6,
                        filter=f"{_like('Description', words)} and DeletionMark eq false")
        if len(rows) > 5:
            raise TooMany("Подходит больше пяти клиентов")
        return {str(row["Description"]).strip(): self.orders_of(row["Ref_Key"], 5) for row in rows}

    # ── продажи ──
    def _movements(self, start: date, end: date) -> list[dict]:
        known = self._sales.get((start, end))
        if known and time.monotonic() - known[0] < SALES_SECONDS:
            return known[1]
        rows = self.get(SALES, select="Period,АналитикаУчетаНоменклатуры_Key,Менеджер_Key,ЗаказКлиента,Количество,СуммаВыручки",
                        filter=f"Active eq true and Period ge datetime'{start:%Y-%m-%d}T00:00:00' "
                               f"and Period le datetime'{end:%Y-%m-%d}T23:59:59'")
        self._sales = {k: v for k, v in self._sales.items() if time.monotonic() - v[0] < SALES_SECONDS}
        self._sales[start, end] = time.monotonic(), rows
        return rows

    def active_sellers(self, today: date) -> set[str]:
        """Кто продавал за последние 30 дней: в справочнике сотни людей, продают десятки."""
        return set(self.sales(today - timedelta(days=30), today))

    def sales(self, start: date, end: date, items=None) -> dict[str, Sold]:
        """{ссылка на продавца: продано за период}, возвраты уже вычтены. items: только эти товары."""
        step = 1 if (end - start).days < 7 else 7
        parts = [(start + timedelta(days=n), min(start + timedelta(days=n + step - 1), end))
                 for n in range(0, (end - start).days + 1, step)]
        keys = {row["Ref_Key"] for row in self._stock_keys(items)} if items is not None else None
        with ThreadPoolExecutor(min(4, len(parts))) as pool:  # больше четырёх запросов сразу 1С не любит
            rows = [row for part in pool.map(lambda p: self._movements(*p), parts) for row in part]
        found: dict[str, Sold] = {}
        for row in rows:
            if keys is not None and row.get("АналитикаУчетаНоменклатуры_Key") not in keys:
                continue
            sold = found.setdefault(row.get("Менеджер_Key") or EMPTY_REF, Sold())
            sold.qty += _amount(row.get("Количество"))
            sold.total += _amount(row.get("СуммаВыручки"))
            if _amount(row.get("Количество")) > 0 and row.get("ЗаказКлиента"):
                sold.orders.add(row["ЗаказКлиента"])
        return found

    # ── склад ──
    def _balances(self) -> dict[str, Decimal]:
        with self._stock_lock:
            if time.monotonic() - self._stock_at > STOCK_SECONDS or not self._stock:
                now = clock.now().replace(microsecond=0)
                rows = self.get("AccumulationRegister_СебестоимостьТоваров/Balance"
                                f"(Period=datetime'{now:%Y-%m-%dT%H:%M:%S}',Dimensions='АналитикаУчетаНоменклатуры')",
                                select="АналитикаУчетаНоменклатуры_Key,КоличествоBalance")
                stock: dict[str, Decimal] = {}
                for row in rows:
                    key = row["АналитикаУчетаНоменклатуры_Key"]
                    stock[key] = stock.get(key, Decimal(0)) + _amount(row.get("КоличествоBalance"))
                self._stock, self._stock_at = stock, time.monotonic()
            return self._stock

    def _stock_keys(self, items) -> list[dict]:
        refs = sorted(items)
        return [row for start in range(0, len(refs), 20) for row in
                self.get(STOCK_KEYS, select="Ref_Key,Номенклатура_Key,МестоХранения,МестоХранения_Type",
                         filter=_by_key("Номенклатура_Key", refs[start:start + 20]))]

    def stock(self, items: dict[str, str]) -> dict[str, dict[str, Decimal]]:
        """{товар: {место: количество}}, только то, что есть в остатке. items: {ссылка: название}."""
        balances = self._balances()
        left = [(items[key["Номенклатура_Key"]], key, balances[key["Ref_Key"]]) for key in self._stock_keys(items)
                if balances.get(key["Ref_Key"])]
        places: dict[str, str] = {}
        for entity in ("Catalog_Склады", "Catalog_СтруктураПредприятия"):
            places |= self.names(entity, [key.get("МестоХранения") for _, key, _ in left
                                          if str(key.get("МестоХранения_Type", "")).endswith(entity)])
        result: dict[str, dict[str, Decimal]] = {}
        for name, key, quantity in left:
            at = result.setdefault(name, {})
            place = places.get(key.get("МестоХранения"), "?")
            at[place] = at.get(place, Decimal(0)) + quantity
        return result

    # ── закупки и курс ──
    def purchases(self, words, start: date, end: date) -> list[Purchase]:
        suppliers = {r["Ref_Key"]: str(r["Description"]).strip() for r in self.get(
            CLIENTS, select="Ref_Key,Description", top=11,
            filter=f"{_like('Description', words)} and DeletionMark eq false")}
        if len(suppliers) > 10:
            raise TooMany("Подходит больше десяти поставщиков")
        if not suppliers:
            return []
        rows = self.get(PURCHASES, select="Ref_Key,Number,Date,Posted,Контрагент_Key,Валюта_Key,СуммаДокумента,"
                                          "Комментарий,Товары",
                        filter=f"Date ge datetime'{start:%Y-%m-%d}T00:00:00' and Date le datetime'{end:%Y-%m-%d}T23:59:59' "
                               "and DeletionMark eq false and "
                               + _by_key("Контрагент_Key", sorted(suppliers)))
        rows = sorted(rows, key=lambda r: r["Date"], reverse=True)[:8]
        names = self.names(ITEMS, [line.get("Номенклатура_Key") for r in rows for line in r.get("Товары") or []])
        return [Purchase(Doc(str(r["Number"]).strip(), _day(r["Date"]), _amount(r.get("СуммаДокумента")), bool(r["Posted"])),
                         suppliers[r["Контрагент_Key"]], self._currency(r.get("Валюта_Key", "")),
                         str(r.get("Комментарий") or "").strip()[:120],
                         [Line(names.get(line.get("Номенклатура_Key"), "товар без названия"),
                               _amount(line.get("Количество"))) for line in r.get("Товары") or []]) for r in rows]

    def usd_rate(self, day: date) -> tuple[date, Decimal] | None:
        usd = [r["Ref_Key"] for r in self.get("Catalog_Валюты", select="Ref_Key,Description")
               if str(r.get("Description") or "").strip().upper() == "USD"]
        if not usd:
            return None
        rows = self.get("InformationRegister_КурсыВалют", top=1, orderby="Period desc",
                        filter=f"Валюта_Key eq guid'{usd[0]}' and Period le datetime'{day:%Y-%m-%d}T23:59:59'")
        return (_day(rows[0]["Period"]), _amount(rows[0]["Курс"])) if rows else None


class StaffDemo(DemoOneC):
    """Выдуманные данные для demo.bat и тестов."""

    def sellers(self):
        return {"s1": "Каримов Акмал", "s2": "Shahzod Yusupov", "s3": "Рахимова Нилуфар", "s4": "Рахимова Дилноза"}

    def products(self):
        return {"i1": "Смартфон Samsung Galaxy A55 8/256 Black", "i2": "Смартфон Samsung Galaxy A55 8/256 Blue",
                "i3": "Смартфон Apple iPhone 15 Pro 256 Gb Black", "i4": "Смартфон Redmi Note 13 8/256 Green"}

    def sales(self, start, end, items=None):
        days = (end - start).days + 1
        rows = (("s1", "i1", 2, 700), ("s1", "i3", 1, 1100), ("s2", "i4", 3, 540), ("s3", "i1", 1, 350))
        found = {}
        for seller, item, qty, total in rows:
            if items is None or item in items:
                sold = found.setdefault(seller, Sold())
                sold.qty += qty * days
                sold.total += total * days
                sold.orders |= {f"{seller}{item}{n}" for n in range(days)}
        return found

    def active_sellers(self, today):
        return {"s1", "s2", "s3", "s4"}

    def card(self, number):
        order = self.order(number)
        if order is None:
            return None
        return Card(order, True, "Каримов Али", "12 месяцев", "Склад Чиланзар",
                    [Line("Смартфон Samsung Galaxy A55 8/256 Black", Decimal(1), order.total)],
                    [Doc("0000-015001", order.date, order.total, True)], [], None, ["Каримов Акмал"])

    def deal(self, number):
        order = self.order(number)
        if order is None:
            return None
        sales = {"demo-1": [Sale("0000-015001", date(2026, 12, 5), True, "s1")], "demo-2": [Sale("0000-014002", date(2026, 11, 10), True, "s2")]}
        return Deal(order, True, "КОтгрузке", "Склад Чиланзар", [("i1", self.products()["i1"], Decimal(1))], sales.get(order.ref, []),
                    {"i1": (order.total, "Розничная цена (UZS)")}, "12 месяцев")

    def sold_prices(self, order):
        return {"i1": (order.total, "Розничная цена (UZS)")}

    def prices(self, item):
        return {"i1": [("Розничная цена (UZS)", Decimal(6_000_000)), ("12 месяцев предоплата 15%", Decimal(7_200_000))]}.get(item, [])

    def sold_imei(self, imei):
        return [Sale("0000-015001", date(2026, 12, 5), True, "s1")] if imei == "350000000000001" else []

    def transfer(self, number, since):
        return {"0000-000001": Transfer(number, date(2026, 12, 20), True, "Склад Чиланзар", "Койлик", ("Телефон 1 шт.",), False),
                "0000-000002": Transfer(number, date(2026, 12, 20), True, "Склад Чиланзар", "Койлик", ("Телефон 1 шт.",), True)}.get(number)

    def return_taken(self, order):
        return None

    def marking(self, code):
        return [("продажа", "0000-015001", date(2026, 12, 5))] if code.startswith("0104780000000001") else []

    def cash_takes(self, since):
        return [("Касса Chilonzor", date(2026, 12, 23), Decimal(500_000)), ("Касса Qoyliq", date(2026, 12, 23), Decimal(90_000))]

    def returned(self, order):
        return []

    def sold_units(self, order):
        return {"350000000000001": "i1"} if order.ref == "demo-1" else {}

    def owed(self, order):
        return order.total

    def papers(self, order):
        paid = Paper(ACQUIRING, "p1", "0000-070001", date(2026, 12, 6), Decimal(600_000), True, False)
        return [paid] if order.ref == "demo-1" else []

    def client_name(self, order):
        return {"client-1": "KARIMOV ALI VALI O‘G‘LI", "client-2": "Рахимов Олим"}[order.client_key]

    def court_receipts(self, start):
        return [Receipt(date(2026, 12, 20), Decimal(44_000), "Qarimov Ali Vali O‘G‘Li", ("demo-1",)),
                Receipt(date(2026, 12, 21), Decimal(955_000), "Aminov Quvondik", ())]

    def client_orders(self, words):
        _like("Description", words)
        return {"Каримов Али": self.orders_of("client-1")} if "karim" in tokens(" ".join(words))[0] else {}

    def stock(self, items):
        have = {"i1": {"Склад Чиланзар": Decimal(4), "Магазин Юнусабад": Decimal(1)}, "i3": {"Склад Чиланзар": Decimal(2)}}
        return {items[ref]: have[ref] for ref in items if ref in have}

    def purchases(self, words, start, end):
        _like("Description", words)
        if "tech" not in tokens(" ".join(words))[0]:
            return []
        return [Purchase(Doc("0000-000777", date(2026, 12, 20), Decimal(12_500), False), "TECH TRADE MCHJ", "USD",
                         "12118 курс", [Line("Смартфон Samsung Galaxy A55 8/256 Black", Decimal(50))])]

    def usd_rate(self, day):
        return date(2026, 12, 25), Decimal("12118.35")
