"""Возврат, приёмка и отмена проведения на выдуманной базе."""
import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote

import pytest

from agent.doing import NotDone, Undoing
from agent.fixes import Fixes, find
from agent.names import Names
from agent.onec_staff import ACQUIRING, ORDERS, RETURNS, SHIPMENTS, Doc, Paper, Sale, StaffDemo
from agent.returns import body, unlike

PHONE, RIDE = "item-phone", "item-ride"
NOW = datetime(2026, 12, 27, 12, 0)


def sale(ride=False):
    def line(n, item, price):
        return {"LineNumber": n, "Номенклатура_Key": item, "АналитикаУчетаНоменклатуры_Key": f"key-{item}", "Количество": 1, "КоличествоУпаковок": 1,
                "Цена": price, "Сумма": price, "СуммаСНДС": price, "СтавкаНДС": "БезНДС", "Серия_Key": "s", "СтатусУказанияСерий": 14, "КодСтроки": n}
    return {"Ref_Key": "sale-1", "Number": "0000-000001", "Date": "2026-12-20T10:00:00", "Posted": True, "DeletionMark": False, "ЗаказКлиента": "order-1",
            "Партнер_Key": "p", "Контрагент_Key": "c", "Склад_Key": "w", "Валюта_Key": "uzs", "Менеджер_Key": "seller", "ПорядокОплаты": "РасчетыВРубляхОплатаВВалюте",
            "СуммаДокумента": 1080 if ride else 1000, "Товары": [line("1", PHONE, 1000)] + ([line("2", RIDE, 80)] if ride else []),
            "ВидыЗапасов": [{"LineNumber": "1", "ВидЗапасов_Key": "own", "Количество": 1, "СуммаСНДС": 1000, "АналитикаУчетаНоменклатуры_Key": f"key-{PHONE}"}],
            "ИмейКоды": [{"LineNumber": "1", "Номенклатура_Key": PHONE, "Имей": "350000000000001", "Серия_Key": "s"}], "Маркировки": []}


class Base:
    """1С с одним заказом. refuse: сколько проведений подряд откажет. spoil: портит созданный документ."""
    base = "https://1c.example/odata/"

    def __init__(self, ride=False, owed=1000, sold=True, papers=(), refuse=0, spoil=False, reason="Не удалось провести документ"):
        self.docs = {SHIPMENTS: [sale(ride)] if sold else [], RETURNS: [], ORDERS: [{"Ref_Key": "order-1", "Number": "ON-26/00001", "Posted": True}],
                     ACQUIRING: [{"Ref_Key": p.ref, "Number": p.number, "Posted": p.posted} for p in papers]}
        self.debt, self.paid, self.refuse, self.spoil, self.reason, self.calls, self.session = owed, list(papers), refuse, spoil, reason, [], self

    def deal(self, number):
        sales = [Sale("0000-000001", date(2026, 12, 20), True, "seller")] if self.docs[SHIPMENTS] else []
        return SimpleNamespace(order=SimpleNamespace(ref="order-1", number=number), shipments=sales, posted=self.docs[ORDERS][0]["Posted"]) if number == "ON-26/00001" else None

    def names(self, _, refs):
        return {ref: {PHONE: "Смартфон", RIDE: "Доставка регион"}[ref] for ref in refs}

    def owed(self, _):
        return Decimal(self.debt)

    def papers(self, _):
        return self.paid

    def returned(self, _):
        return [Doc(d["Number"], date(2026, 12, 27), Decimal(1000), d["Posted"]) for d in self.docs[RETURNS] if not d["DeletionMark"]]

    def get(self, entity, filter="", select="", **_):
        rows = self.docs.get(entity, [])
        if filter.startswith("Ref_Key"):
            return [dict(d) for d in rows if d["Ref_Key"] in filter]
        return [dict(d) for d in rows if not d.get("DeletionMark") and (d["Posted"] or "Posted" not in filter)]

    def request(self, method, url, json, headers, timeout):
        path = unquote(url).removeprefix(self.base)
        self.calls.append((method, path))
        entity = path.split("(")[0].split("?")[0]
        if "(" not in path:
            new = {**json, "Ref_Key": f"new-{len(self.calls)}", "Number": "0000-000900", "Posted": False, "DeletionMark": False}
            if self.spoil:
                new["СуммаДокумента"] = 5
            self.docs.setdefault(entity, []).append(new)
            return SimpleNamespace(status_code=201, ok=True, json=lambda: dict(new))
        doc = next(d for d in self.docs[entity] if d["Ref_Key"] in path)
        if method == "PATCH":
            assert json == {"DeletionMark": True} and doc["Ref_Key"].startswith("new-")  # на удаление только своё
            doc.update(json)
        elif "/Post" in path and self.refuse:
            self.refuse -= 1
            return SimpleNamespace(status_code=500, ok=False, json=lambda: {"odata.error": {"message": {"value": self.reason}}})
        else:
            doc["Posted"] = "/Post" in path
        return SimpleNamespace(status_code=200, ok=True, json=lambda: {})


def undo(base, tmp_path, **more):
    return Undoing(base, tmp_path, today=lambda: NOW.date(), now=lambda: NOW, **more)


def paper(amount, posted=True, back=False, day=date(2026, 12, 21)):
    return Paper(ACQUIRING, f"pay-{amount}", f"0000-{amount}", day, Decimal(amount), posted, back)


def test_return_is_a_copy_of_the_sale():
    made = body(sale(), "seller", NOW, debt=1000)
    assert made["ДокументРеализации"] == "sale-1" and made["СуммаДокумента"] == 1000 and made["ПорядокОплаты"] == "РасчетыВРубляхОплатаВРублях"
    assert [row["Имей"] for row in made["ИмейКоды"]] == ["350000000000001"] and made["Товары"][0]["КодСтроки"] == "0"
    assert [(p["Заказ"], p["Сумма"]) for p in made["РасшифровкаПлатежа"]] == [("order-1", 1000)]


def test_money_the_client_already_paid_stays_with_the_client():
    for debt, parts in ((0, [("", 1000)]), (-50, [("", 1000)]), (300, [("order-1", 300), ("", 700)]), (5000, [("order-1", 1000)])):
        assert [(p["Заказ"], p["Сумма"]) for p in body(sale(), "seller", NOW, debt=debt)["РасшифровкаПлатежа"]] == parts


def test_delivery_never_goes_into_the_return():
    made = body(sale(ride=True), "seller", NOW, {RIDE}, 1080)
    assert made["СуммаДокумента"] == 1000 and [line["Номенклатура_Key"] for line in made["Товары"]] == [PHONE]


def test_unlike_sees_every_difference():
    made = body(sale(), "seller", NOW)
    assert unlike(made, made) == []
    other = {**made, "Склад_Key": "x", "ИмейКоды": [], "Товары": [{**made["Товары"][0], "Цена": 1}]}
    assert unlike(made, other) == ["Склад_Key", "Товары.Цена", "ИмейКоды: строк 0 вместо 1"]


def test_return_then_goods_accepted(tmp_path):
    base = Base()
    made = undo(base, tmp_path).goods_back("ON-26/00001")
    assert (made.what, made.number) == ("возврат", "0000-000900") and base.docs[RETURNS][0]["Posted"] and (tmp_path / made.copy).exists()
    assert undo(base, tmp_path).accept("ON-26/00001").what == "приходный ордер"
    order = base.docs["Document_ПриходныйОрдерНаТовары"][0]
    assert order["Posted"] and order["Распоряжение"] == base.docs[RETURNS][0]["Ref_Key"] and order["Товары"][0]["СтатусИмей"] == "*"
    for again in (undo(base, tmp_path).goods_back, undo(base, tmp_path).accept):
        with pytest.raises(NotDone, match="уже есть"):
            again("ON-26/00001")


@pytest.mark.parametrize("base", [Base(refuse=9), Base(spoil=True), Base(refuse=9, reason="Период закрыт")])
def test_failed_return_leaves_nothing_behind(base, tmp_path):
    with pytest.raises(NotDone, match="пометил на удаление"):
        undo(base, tmp_path).goods_back("ON-26/00001")
    left = base.docs[RETURNS][0]
    assert left["DeletionMark"] and not left["Posted"] and base.docs[SHIPMENTS][0] == sale()


def test_epos_only_after_refusal(tmp_path):
    from contextlib import contextmanager
    used = []

    @contextmanager
    def pause():
        used.append(1)
        yield

    undo(Base(), tmp_path, pause=pause).goods_back("ON-26/00001")
    assert not used
    undo(Base(refuse=1), tmp_path, pause=pause).goods_back("ON-26/00001")
    assert used == [1]
    with pytest.raises(NotDone):  # отказ по другой причине EPOS не касается
        undo(Base(refuse=1, reason="Период закрыт"), tmp_path, pause=pause).goods_back("ON-26/00001")
    assert used == [1]


@pytest.mark.parametrize("base, args, why", [
    (Base(ride=True), {}, "доставка"), (Base(sold=False), {}, "реализаций у заказа: 0")])
def test_return_is_not_started(base, args, why, tmp_path):
    with pytest.raises(NotDone, match=why):
        undo(base, tmp_path).goods_back("ON-26/00001", **args)
    assert base.calls == []


def test_call_off(tmp_path):
    base = Base(sold=False)
    assert undo(base, tmp_path).call_off("ON-26/00001").what == "отмена проведения заказа" and not base.docs[ORDERS][0]["Posted"]
    base = Base(papers=[paper(250), paper(300)])
    assert undo(base, tmp_path).call_off("ON-26/00001", 250).number == "0000-250"
    assert [d["Posted"] for d in base.docs[ACQUIRING]] == [False, True] and base.docs[SHIPMENTS][0]["Posted"]


@pytest.mark.parametrize("base, amount, why", [
    (Base(), None, "нужен возврат"), (Base(sold=False, papers=[paper(250)]), None, "есть оплата"), (Base(papers=[paper(250)]), 777, "оплат на эту сумму: 0"),
    (Base(papers=[paper(250), paper(250)]), 250, "оплат на эту сумму: 2"), (Base(papers=[paper(250, day=date(2026, 11, 3))]), 250, "прошлый месяц")])
def test_call_off_is_not_started(base, amount, why, tmp_path):
    with pytest.raises(NotDone, match=why):
        undo(base, tmp_path).call_off("ON-26/00001", amount)
    assert base.calls == []


# ── что бот готовит для человека ──
class Shop(StaffDemo):
    def __init__(self, papers=(), backs=(), ride=False, sold=True, posted=True):
        super().__init__()
        self.paid, self.backs, self.ride, self.sold, self.is_posted = list(papers), list(backs), ride, sold, posted

    def papers(self, order):
        return self.paid

    def returned(self, order):
        return self.backs

    def deal(self, number):
        deal = super().deal(number)
        deal.posted = self.is_posted
        if self.ride:
            deal.lines.append(("ride", "Доставка регион рассрочка", Decimal(1)))
            deal.prices["ride"] = (Decimal(80_000), "")
        if not self.sold:
            deal.shipments = []
        return deal


@pytest.mark.parametrize("shop, text, state, keys", [
    (Shop(), "ON-26/00001 vozvrat qilib bering tovar skladda", "план", ["fix_ret", "fix_ret_how"]),
    (Shop(), "ON-26/00001 vozvrat qilib bering", "человек", ["fix_ret", "fix_ret_how", "ask_goods"]),
    (Shop([paper(500_000)]), "ON-26/00001 vozvrat qilib bering tovar skladda", "человек", ["fix_ret", "fix_ret_how", "ask_money"]),
    (Shop(backs=[Doc("1", NOW.date(), Decimal(5), True)]), "ON-26/00001 vozvrat qilib bering", "решено", ["fix_ret_done"]),
    (Shop(backs=[Doc("1", NOW.date(), Decimal(5), False)]), "ON-26/00001 vozvrat qilib bering", "план", ["fix_ret_draft"]),
    (Shop(ride=True), "ON-26/00001 dostavka summasini ochirib bering vozvrat bovoti", "человек", ["ask_dlv"]),
    (Shop(ride=True), "ON-26/00001 dostavka summasini ochirib bering, chiqmagan", "план", ["fix_dlv_off"]),
    (Shop(ride=True), "ON-26/00002 dostavka summasini ochirib bering, chiqmagan", "человек", ["fix_dlv_off", "fix_price_old"]),
    (Shop(), "ON-26/00001 dostavka summasini ochirib bering vozvrat bovoti", "решено", ["fix_dlv_none"]),
    (Shop(sold=False), "ON-26/00001 shuni otmen qilib bering", "план", ["fix_off"]),
    (Shop(sold=False), "ON-26/00001 dostavka summasini ochirib bering", "человек", ["fix_state", "fix_state_none", "fix_state_left"]),
    (Shop([paper(500_000)], sold=False), "ON-26/00001 shuni otmen qilib bering", "человек", ["fix_off", "ask_money"]),
    (Shop(sold=False, posted=False), "ON-26/00001 shuni otmen qilib bering", "решено", ["fix_off_done"]),
    (Shop([paper(250_000)]), "ON-26/00001 250,000 tolov otmen qilib bering", "план", ["fix_unpay"]),
    (Shop([paper(250_000, posted=False)]), "ON-26/00001 250,000 tolov otmen qilib bering", "решено", ["fix_unpay_done"]),
    (Shop([paper(250_000, day=date(2026, 11, 2))]), "ON-26/00001 250,000 tolov otmen qilib bering", "человек", ["fix_unpay"]),
    (Shop([paper(250_000), paper(300_000)]), "ON-26/00001 tolovini otmen qilib bering", "человек", ["ask_unpay"]),
    (Shop([paper(250_000), paper(250_000)]), "ON-26/00001 ko'p pul yechilgan ekan 250 000 qaytarib bering", "человек", ["fix_back"]),
    (Shop([paper(250_000), paper(250_000, back=True)]), "ON-26/00001 ko'p pul yechilgan ekan 250 000 qaytarib bering", "решено", ["fix_back_done"])])
def test_cancel_is_prepared(shop, text, state, keys):
    found = Fixes(shop, Names(shop), NOW.date()).solve(find(text))
    assert (found.state, [key for key, _ in found.lines]) == (state, keys)
    assert all(found.text(lang) for lang in ("ru", "uz")) and "{" not in found.text("ru") + found.text("uz")


def test_only_a_person_can_start_writing():
    """Бот, слежение и ответы не должны знать про doing.py."""
    for file in Path("agent").glob("*.py"):
        if file.name not in ("doing.py", "__main__.py", "epos.py"):
            text = file.read_text(encoding="utf-8")
            assert "import doing" not in text and "from .doing" not in text and '"PATCH"' not in text, file.name


# ── перенести деньги, вернуть часть ──
class Two(Shop):
    """Два заказа одного клиента. live: {заказ: оплаты}, owe: долг по первому."""

    def __init__(self, live, owe=0, back=True, client="client-1"):
        super().__init__(backs=[Doc("1", NOW.date(), Decimal(5), True)] if back else [])
        self.live, self.owe, self.client = live, Decimal(owe), client

    def papers(self, order):
        return self.live.get(order.number, [])

    def returned(self, order):
        return self.backs if order.number == "ON-26/00001" else []

    def owed(self, order):
        return self.owe

    def orders_of(self, client_key, limit=15):
        return [self.deal(number).order for number in ("ON-26/00001", "ON-26/00002", "ON-26/00003")]

    def deal(self, number):
        from dataclasses import replace
        deal = super().deal("ON-26/00001" if number == "ON-26/00003" else number)
        deal.order = replace(deal.order, number=number, client_key=self.client if number == "ON-26/00002" else "client-1")
        return deal


A, B = "ON-26/00001", "ON-26/00002"
MOVE = f"{A} vozvrat bo'ldi {B} yengi zakaziga pulini o'tkazib bering"


@pytest.mark.parametrize("shop, text, state, keys", [
    (Two({A: [paper(300_000), paper(20_000)]}), MOVE, "план", ["fix_move", "fix_move"]),
    (Two({B: [paper(300_000)]}), MOVE, "решено", ["fix_move_there"]),
    (Two({}), MOVE, "человек", ["fix_move_none"]),
    (Two({A: [paper(300_000, day=date(2026, 11, 3))]}), MOVE, "человек", ["fix_move", "fix_move_old"]),
    (Two({A: [paper(300_000)]}, client="client-2"), MOVE, "человек", ["fix_move", "fix_move_client"]),
    (Two({A: [paper(300_000)]}, back=False), MOVE, "человек", ["ask_move_sum"]),
    (Two({A: [paper(300_000)]}, back=False, owe=-50_000), MOVE, "план", ["fix_move_part"]),
    (Two({A: [paper(300_000), paper(50_000)]}, back=False, owe=-50_000), MOVE, "план", ["fix_move"]),
    (Two({A: [paper(300_000)]}, back=False), f"{A} bu shartnomadagi 100 000 somni {B} bunga o'tkazish kerak", "план", ["fix_move_part"]),
    (Two({A: [paper(300_000)]}, back=False), f"{A} bu shartnomadagi 900 000 somni {B} bunga o'tkazish kerak", "человек", ["fix_pay_absent", "fix_pay_last"]),
    (Two({A: [paper(300_000)], B: [paper(5_000)]}), f"{A} {B} pul o'tkazish", "человек", ["ask_move"])])
def test_money_is_moved(shop, text, state, keys):
    wish = find(text)
    assert wish.kind == "перенос"
    found = Fixes(shop, Names(shop), NOW.date()).solve(wish)
    assert (found.state, [key for key, _ in found.lines]) == (state, keys)
    assert "{" not in found.text("ru") + found.text("uz")


@pytest.mark.parametrize("text, ends", [
    ("ON-26/00001 vozvrat bo`ldi ON-26/00002 yengi zakaziga pulini o`tkazib bering", (A, B)),
    ("ON-26/00001 шу договорга ON-26/00002 шуни суммасини откизиб берин", (B, A)),
    ("ON-26/00001 ON-26/00002 bundagi pulni unga otkazip berish kerak", (B, A)),
    ("ON-26/00001 маши догорга толаворган клиент, 130 000,00 отказиш кере ON-26/00002 шу договорга", (A, B)),
    ("ON-26/00001 шуни пулини шу дог га отказиб берила ON-26/00002 склад адашиб возврат кворибти", (A, B)),
    ("ON-26/00001 otmen bo'ldi ON-26/00002 qaytadan chiqdi to'lovini o'tkazib berila", (A, B)),
    ("ON-26/00001 vozvrat bo'ldi ON-26/00002 pulini shunga o'tkazib berila", (A, B)),
    ("шу договордан ON-26/00001 шу йенги договорга пулини отказиб берила ON-26/00002 биринчи договор возврат боладиде", (A, B)),
    ("ON-26/00001 80 000 ни on-26/00002 утказиб беризлар", (A, B)),
    ("ON-26/00001 shu dogovorga 120 000 tashiman dp ON-26/00002 shu dogovorga tashavorgan", (B, A)),
    ("ON-26/00001 shundan ON-26/00002 shunga pulini o'tkizib bering", (A, B)),
    ("ON-26/00001 ON-26/00002", None), ("ON-26/00001 pulini o'tkazing", None)])
def test_which_way_the_money_goes(text, ends):
    from agent.fixes import plain
    from agent.moves import way
    assert way(text, plain) == ends


def test_part_of_the_goods(shop=None):
    class Many(Shop):
        def sold_units(self, order):
            return {"350000000000001": "i1", "350000000000002": "i1"}

        def deal(self, number):
            deal = super().deal(number)
            deal.lines.append(("tv", "Телевизор Artel 32", Decimal(1)))
            deal.prices["tv"] = (Decimal(2_000_000), "")
            return deal

    def keys(text):
        return [key for key, _ in Fixes(Many(), Names(Many()), NOW.date()).solve(find(text)).lines]
    assert keys(f"{A} 350000000000002 shuni vozvrat qilib bering tovar skladda") == ["fix_ret_part", "fix_ret_how"]
    assert keys(f"{A} 350000000000009 shuni vozvrat qilib bering") == ["fix_part_alien"]
    assert keys(f"{A} televizor artel vozvrat qilib bering tovar skladda") == ["fix_ret", "fix_ret_how", "ask_part"]
    assert keys(f"{A} vozvrat qilib bering tovar skladda") == ["fix_ret", "fix_ret_how"]


def lot():
    """Реализация на 5 штук одного телефона."""
    one = sale()
    one["Товары"][0] |= {"Количество": 5, "КоличествоУпаковок": 5, "Сумма": 5000, "СуммаСНДС": 5000}
    one["ВидыЗапасов"][0] |= {"Количество": 5, "СуммаСНДС": 5000}
    one["ИмейКоды"] = [{"Номенклатура_Key": PHONE, "Имей": str(n), "Серия_Key": "s"} for n in range(5)]
    return one | {"СуммаДокумента": 5000}


def test_partial_return():
    from agent.returns import pick
    made = body(lot(), "seller", NOW, debt=9999, part=pick(lot(), ["1", "3"]), imeis=["1", "3"])
    line, kind = made["Товары"][0], made["ВидыЗапасов"][0]
    assert (made["СуммаДокумента"], line["Количество"], line["КоличествоУпаковок"], line["Сумма"], kind["Количество"], kind["СуммаСНДС"]) == (2000, 2, 2, 2000, 2, 2000)
    assert [row["Имей"] for row in made["ИмейКоды"]] == ["1", "3"]
    for wrong in ({"imeis": ["77"]}, {"items": {PHONE: 9}}, {"items": {PHONE: 2}}, {"items": {"нет такого": 1}}):
        with pytest.raises(ValueError):
            pick(lot(), **wrong)


def order_with_ride(stages):
    lines = [{**line, "Отменено": False, "КлючСвязи": line["LineNumber"]} for line in sale(ride=True)["Товары"]]
    return {"Ref_Key": "order-1", "Number": "ON-26/00001", "СуммаДокумента": 1080, "Товары": lines, "ЭтапыГрафикаОплаты": [{"LineNumber": str(n), "СуммаПлатежа": x} for n, x in enumerate(stages, 1)]}


@pytest.mark.parametrize("stages, left", [([1080], [1000]), ([270] * 4, [250] * 4), ([360] * 3, [334, 334, 332]), ([580, 500], [500, 500])])
def test_delivery_is_taken_out(stages, left):
    from agent.returns import no_delivery
    was = sale(ride=True) | {"СуммаВзаиморасчетов": 1080, "ЭтапыГрафикаОплаты": [{"LineNumber": "1", "СуммаПлатежа": 1080, "СуммаВзаиморасчетов": 1080}],
                             "СкидкиНаценки": [{"LineNumber": "1", "КлючСвязи": "1"}, {"LineNumber": "2", "КлючСвязи": "2"}]}
    was["Товары"] = [{**line, "КлючСвязи": line["LineNumber"]} for line in was["Товары"]]
    asked, sold = no_delivery(order_with_ride(stages), was, {RIDE})
    assert [stage["СуммаПлатежа"] for stage in asked["ЭтапыГрафикаОплаты"]] == left and asked["СуммаДокумента"] == sold["СуммаДокумента"] == 1000
    assert [line["Отменено"] for line in asked["Товары"]] == [False, True] and [line["Номенклатура_Key"] for line in sold["Товары"]] == [PHONE]
    assert sold["ЭтапыГрафикаОплаты"][0]["СуммаВзаиморасчетов"] == 1000 and [row["КлючСвязи"] for row in sold["СкидкиНаценки"]] == ["1"]
    with pytest.raises(ValueError):
        no_delivery(order_with_ride(stages), sale(), {RIDE})


def test_payment_points_to_the_other_order():
    from agent.moves import moved
    row = {"LineNumber": "1", "Заказ": "o1", "ОснованиеПлатежа": "o1", "Партнер_Key": "p", "Сумма": 300, "СуммаВзаиморасчетов": 300, "ВалютаВзаиморасчетов_Key": "uzs"}
    card, there = {"Контрагент_Key": "c", "Партнер_Key": "p", "РасшифровкаПлатежа": [row]}, {"Ref_Key": "o2", "Number": "ON-26/00002", "Date": "2026-12-10T09:36:53",
                                                                                         "Контрагент_Key": "c", "Партнер_Key": "p", "Валюта_Key": "uzs"}
    made = moved(card, "o1", there)
    assert made["РасшифровкаПлатежа"][0]["Заказ"] == made["РасшифровкаПлатежа"][0]["ОснованиеПлатежа"] == "o2" and "Основание" not in made
    assert moved({**card, "ДокументОснование": "o1"}, "o1", there)["Основание"] == "Заказ клиента ON-26/00002 от 10.12.2026 9:36:53"
    assert [(r["Заказ"], r["Сумма"]) for r in moved(card, "o1", there, 100)["РасшифровкаПлатежа"]] == [("o1", 200), ("o2", 100)]
    for wrong in ((card, "o9", there), (card, "o1", there | {"Валюта_Key": "usd"}), (card, "o1", there, 500), (card, "o1", there | {"Контрагент_Key": "z"}, 100)):
        with pytest.raises(ValueError):
            moved(*wrong)


# ── запись: перенос оплаты и доставка, только на выдуманной 1С ──
class Desk(Base):
    """Правка готовых документов. bad: какой по счёту PATCH испортить."""

    def __init__(self, bad=0, stages=(1080,), day="2026-12-20", client="c", when=date(2026, 12, 21), **more):
        super().__init__(ride=True, **more)
        self.bad, self.when = bad, when
        ride = sale(ride=True) | {"Date": f"{day}T10:00:00", "СуммаВзаиморасчетов": 1080, "СкидкиНаценки": [],
                                  "ЭтапыГрафикаОплаты": [{"LineNumber": "1", "СуммаПлатежа": 1080, "СуммаВзаиморасчетов": 1080}]}
        ride["Товары"] = [{**line, "КлючСвязи": line["LineNumber"]} for line in ride["Товары"]]
        common = {"Posted": True, "Date": "2026-12-20T10:00:00", "Партнер_Key": "p", "Валюта_Key": "uzs"}
        self.docs = {SHIPMENTS: [ride], RETURNS: [], ORDERS: [order_with_ride(stages) | common | {"Контрагент_Key": "c"},
                                                              {**common, "Ref_Key": "order-2", "Number": B, "Контрагент_Key": client}],
                     ACQUIRING: [{"Ref_Key": "pay-300", "Number": "0000-300", "Posted": True, "Date": "2026-12-21T10:00:00", "СуммаДокумента": 300, "Контрагент_Key": "c", "Партнер_Key": "p",
                                  "РасшифровкаПлатежа": [{"LineNumber": "1", "Заказ": "order-1", "ОснованиеПлатежа": "order-1", "Партнер_Key": "p", "Сумма": 300,
                                                          "СуммаВзаиморасчетов": 300, "ВалютаВзаиморасчетов_Key": "uzs"}]}]}

    def deal(self, number):
        return SimpleNamespace(order=SimpleNamespace(ref={A: "order-1", B: "order-2"}[number], number=number), shipments=[], posted=True) if number in (A, B) else None

    def papers(self, order):
        return [paper(300, day=self.when)] if order.ref == "order-1" else []

    def request(self, method, url, json, headers, timeout):
        if method != "PATCH":
            return super().request(method, url, json, headers, timeout)
        path = unquote(url).removeprefix(self.base)
        self.calls.append((method, path))
        doc = next(d for d in self.docs[path.split("(")[0]] if d["Ref_Key"] in path)
        self.bad -= 1
        doc.update(json, **({"СуммаДокумента": 7} if self.bad == 0 else {}))
        return SimpleNamespace(status_code=200, ok=True, json=lambda: {})


def snapshot(base):
    import copy
    return copy.deepcopy(base.docs)


def test_payment_is_moved(tmp_path):
    base = Desk()
    made = undo(base, tmp_path).move(A, B)
    assert base.docs[ACQUIRING][0]["РасшифровкаПлатежа"][0]["Заказ"] == "order-2" and "перенесена" in made.what
    assert json.loads((tmp_path / made.copy).read_text(encoding="utf-8"))["документы"][0]["РасшифровкаПлатежа"][0]["Заказ"] == "order-1"
    base = Desk()
    undo(base, tmp_path).move(A, B, Decimal(100))
    assert [(r["Заказ"], r["Сумма"]) for r in base.docs[ACQUIRING][0]["РасшифровкаПлатежа"]] == [("order-1", 200), ("order-2", 100)]


def test_delivery_is_removed(tmp_path):
    base = Desk()
    undo(base, tmp_path).no_ride(A)
    assert base.docs[SHIPMENTS][0]["СуммаДокумента"] == base.docs[ORDERS][0]["СуммаДокумента"] == 1000
    assert [line["Отменено"] for line in base.docs[ORDERS][0]["Товары"]] == [False, True] and len(base.docs[SHIPMENTS][0]["Товары"]) == 1


@pytest.mark.parametrize("bad, act", [(1, "move"), (1, "ride"), (2, "ride")])
def test_everything_returns_if_it_went_wrong(tmp_path, bad, act):
    base = Desk(bad=bad)
    was = snapshot(base)
    with pytest.raises(NotDone, match="Вернул как было"):
        undo(base, tmp_path).move(A, B) if act == "move" else undo(base, tmp_path).no_ride(A)
    assert base.docs == was


@pytest.mark.parametrize("base, act, text", [
    (Desk(refuse=1), "ride", "Ничего не менял"), (Desk(day="2026-11-20"), "ride", "прошлый месяц"), (Desk(stages=(5,)), "ride", "меньше доставки"), (Desk(stages=(1080, 5)), "ride", "пересчитает человек"),
    (Desk(client="z"), "move", "разные клиенты"), (Desk(when=date(2026, 11, 2)), "move", "прошлый месяц"), (Desk(), "big", "нет такой оплаты")])
def test_nothing_is_written_when_unsure(tmp_path, base, act, text):
    was = snapshot(base)
    with pytest.raises(NotDone, match=text):
        undo(base, tmp_path).no_ride(A) if act == "ride" else undo(base, tmp_path).move(A, B, Decimal(900) if act == "big" else None)
    assert base.docs == was and not [c for c in base.calls if c[0] == "PATCH"]


@pytest.mark.parametrize("live, state, keys", [({A: [paper(300_000)]}, "план", ["fix_move"]), ({}, "человек", ["ask_move_from"]),
                                               ({"ON-26/00003": [paper(5_000)]}, "человек", ["ask_move_from"])])
def test_only_the_new_order_is_named(live, state, keys):
    shop = Two(live)
    wish = find(f"{B} yengi zakaziga pulini o'tkazib bering")
    assert wish.kind == "перенос"
    found = Fixes(shop, Names(shop), NOW.date()).solve(wish)
    assert (found.state, [key for key, _ in found.lines]) == (state, keys)


def test_sum_copied_from_1c():
    from agent.fixes import amounts
    assert amounts("130\u00a0000,00 shu summani") == (Decimal(130_000),)


@pytest.mark.parametrize("stages, fee, left", [([223_000] * 10 + [222_000] * 7 + [220_000], 80_000, [218_000] * 18), ([442_000] + [362_000] * 23, 80_000, [362_000] * 24)])
def test_schedule_without_delivery_looks_like_1c_made_it(stages, fee, left):
    from agent.returns import _shorter
    assert [row["СуммаПлатежа"] for row in _shorter([{"СуммаПлатежа": x} for x in stages], fee)] == left


def test_schedule_with_a_down_payment_is_for_a_person():
    from agent.returns import _shorter
    with pytest.raises(ValueError, match="человек"):
        _shorter([{"СуммаПлатежа": x} for x in [1_505_000] + [1_380_000] * 11], 80_000)
