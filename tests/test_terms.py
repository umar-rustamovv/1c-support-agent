"""Соглашение, график рассрочки, платёжный день и номер заказа из соседнего сообщения."""
import asyncio
from datetime import date
from decimal import Decimal

import pytest

from agent.bot import Bot, neighbour
from agent.config import KNOWLEDGE
from agent.fixes import Fixes, amounts, find, plain
from agent.knowledge import Knowledge
from agent.names import Names
from agent.onec_staff import StaffDemo
from agent.staff import RIGHTS, Person
from agent.store import Store
from agent.terms import CASH, wanted

TODAY = date(2026, 12, 23)
A, B = "ON-26/00001", "ON-26/00002"


@pytest.mark.parametrize("text, agreement, months, monthly, first, day", [
    ("shuni soglasheniyasini imanga o'zgartirib bering", "IMAN PAY", 0, 0, 0, 0),
    ("соглашенияни алифшоп маркетплейс килиб беринг", "Alifshop Marketplace", 0, 0, 0, 0),
    ("буни соглашениясини иманумСамсунг килиб беринг", "IMANUM-SAMSUNG Marketplace", 0, 0, 0, 0),
    ("соглашение хато кетиб қолган, имандан сотилган типовое бўб қолган", "IMAN PAY", 0, 0, 0, 0),
    ("типовое соглашение без договора килиб беринг", CASH, 0, 0, 0, 0),
    ("мижозга нахтга сотгандик номини узгартирсак буладими", "", 0, 0, 0, 0),
    ("shuni alifshopga o'zgartirib bering", "Alifshop Marketplace", 0, 0, 0, 0),
    ("mijoz naqdga olgan edi, chek chiqmadi", "", 0, 0, 0, 0),
    ("oylik to'lovi 1 000 000 dan 12 oyga qilib bering", "12 месяцев", 12, 1_000_000, 0, 0),
    ("1 oyga 4.000.000 keyin 12 oyga 700.000 dan qilib berila", "12 месяцев", 12, 700_000, 4_000_000, 0),
    ("Call center adashib Imanpay qivoribdi soglasheniyasini o'zimizdan oldi 12 oyga", "12 месяцев", 12, 0, 0, 0),
    ("shu dogovirda karta urilib ketdi shuni naxt qilib bering", "", 0, 0, 0, 0),
    ("bu klient 2 400 000 birinchi to'lov qilmoqchi 12 oyga to'g'irlab bering", "12 месяцев", 12, 800_000, 2_400_000, 0),
    ("to'lov kunlarini har oy 30 sanaga qo'yib bering", "", 0, 0, 0, 30),
    ("to'lov kunini 15 chi qilib bering", "", 0, 0, 0, 15)])
def test_what_terms_are_asked(text, agreement, months, monthly, first, day):
    got = wanted(plain(text), amounts(text), Decimal(12_000_000), 12)
    assert (got.agreement, got.months, got.monthly, got.first, got.day) == (agreement, months, monthly, first, day)


@pytest.mark.parametrize("text, key", [("soglasheniyani alifshop qilib bering", "fix_terms_agr"), ("to'lov kunini 28 sanaga qo'yib bering", "fix_terms_day"),
                                       ("soglasheniyani 12 oyga qilib bering", "fix_terms_same"), ("grafigini to'g'irlab bering", "ask_terms")])
def test_plan_for_terms(text, key):
    wish = find(f"{A} {text}")
    found = Fixes(StaffDemo(), Names(StaffDemo()), TODAY).solve(wish)
    assert wish.kind == "договор" and key in [k for k, _ in found.lines]
    assert "{" not in found.text("ru") + found.text("uz")


@pytest.mark.parametrize("near, number", [((f"{A} qarang", "xop"), A), ((A, f"{B} chi"), B), ((f"{A} va {B}",), ""), ((), "")])
def test_number_from_the_neighbour(near, number):
    assert neighbour(near) == number


def test_bot_takes_the_number_nearby_but_leaves_it_to_a_person():
    bot = Bot(StaffDemo(), Store(":memory:"), Knowledge(KNOWLEDGE), today=lambda: TODAY)
    person = Person(1, "Акмал", frozenset(RIGHTS))
    ask = lambda near: asyncio.run(bot.decide("shuni soglasheniyasini alifshop qilib bering", [], 1, person, near))
    assert ask((f"{A} shu zakaz",)).action == "human" and A in ask((f"{A} shu zakaz",)).solution
    assert ask(()).action == "reply" and A not in ask(()).solution  # номера нет нигде: спросить


@pytest.mark.parametrize("text, start, day", [("1 to'lovlarini 10 fevralga qo'yib berila", (10, 2), 0), ("to'lov kunlarini 16.09.2024 ga qo'yib bering", (16, 9), 0),
                                              ("to'lov sanasini 30-ga qo'yib bering", (0, 0), 30), ("to'lovini 16 ga qo'yib berish kerak", (0, 0), 16), ("12 oyga qilib bering", (0, 0), 0)])
def test_payment_dates(text, start, day):
    got = wanted(plain(text), amounts(text), Decimal(12_000_000), 12)
    assert (got.start, got.day) == (start, day)


def test_gift_is_added():
    class Gifts(StaffDemo):
        def products(self):
            return super().products() | {"g1": "ZTE Gift (Vacuum mug)"}

    def solve(text):
        found = Fixes(Gifts(), Names(Gifts()), TODAY).solve(find(f"{A} {text}"))
        return found.state, [key for key, _ in found.lines]
    assert solve("shu dogovorga sovg'asini qo'shish esdan chiqibdi ZTE Gift Vacuum mug qo'shib bering") == ("человек", ["fix_add_gift"])
    assert solve("shu dogovorga narsa qo'shib bering") == ("вопрос", ["ask_add"])
