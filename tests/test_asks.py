"""Просьбы не про договор, поиск МИБ и других договоров. Фразы взяты из переписки, имена и номера выдуманы."""
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from agent.asks import is_request
from agent.fixes import Fixes, amounts, find, plain
from agent.onec import Payment, count_debt
from agent.names import Names
from agent.onec_staff import _DEBTOR, _ON_SHOW, Receipt, StaffDemo
from agent.watch import TALK, Watcher
from agent.words import same_person
from test_bot import TESTER_, ask, bot


@pytest.mark.parametrize("text, kind", [
    ("Sinim / 40.000 zayafka qilib berolisizmi bugun", "заявка"), ("954$ zayafka qilib berolisizmi", "заявка"), ("Zayafka nomerini tashab berarsiz", "заявка"),
    ("Karimov Ali / yangi sotuchi 1cga qoshib berila", "сотрудник"), ("Ассаламу алейкум / Сотучилани кошиб берила", "сотрудник"),
    ("ON-26/00001 / Доставка / 30 000,00 / шуни оп  таша   кере  заказзи  ичидан", "доставка"),
    ("epos togirlash keremi diyman", "маркировка"), ("kassa almashib qovott nma qsam boladi / qarab berila", "касса"),
    ("? / шуни кабул киберинг", "приёмка"), ("peremesheniya qb berolislami", "приёмка"),
    ("1 с кирмаяпти / адрес беринг илтимос", "доступ"), ("zakaz sozdat qb bomayapt shun korb berila", "доступ"),
    ("Вентилятор Nikei / шу товар канкуляторда куринмаяпти шуни куринадигон килиб берила илтимос", "товар"),
    ("Dogovor ham tawab berolismi", "документ"), ("Соволим бор нега Мани ойлигим кам чикан", "зарплата"),
    ("sinim shuni sebesi qancha ekan ko`rib berolisizmi", "цена"), ("assalamu aleykum / shu ikkuncgisini yoq qb berila", "отмена"),
    ("RN-26/00048 / bundayam 0.85 so`m qobdi", "закрыть"), ("QQ-26/01863 shuni 37 min som qilib berila iltimos", "цена"),
    ("Assalomalekum / to'g'irlab berolismi shuni ?", "уточнить"),
    # Это рассказ, а не просьба
    ("qabul qildim", None), ("Assalom aleykum priyomka qilindi", None), ("Hozir koraman aka 1 minut", None), ("31 ta ayfonni bugun hal qilib beraman", None),
    ("Bervordim Alisher akadan hozir", None)])
def test_requests_without_a_contract(text, kind):
    wish = find(text.replace(" / ", "\n"))
    assert (wish.kind if wish else None) == kind


def test_talk_is_not_counted_as_a_request():
    for text in ("05.12", "Да", "Hozir qilib koramiz", "bugun men sergelida", "hozir aka\nzakaz chiqarib olay"):
        assert not is_request(plain(text)), text
        assert Watcher._label(text, ask(text)) in (TALK, "только приветствие"), text
    for text in ("nega buyoda korinmayapti", "Качон толик продажани киргизиласиз", "Iltimos mijoz kutib qoldila", "28 sanadagi summani hozir yuborsam buladimi?"):
        assert is_request(plain(text)), text


def test_greeting_with_a_question_does_not_crash():
    assert ask("Assalomu Alekum\n166 expressdan Dogovor jonatishdimi ?").action in ("human", "reply", "silent")


def test_request_for_money():
    assert "40 000 UZS" in ask("sinim 40.000 zayafka qilib berolisizmi", person=TESTER_).solution
    assert "954 USD" in ask("954$ zayafka qilib berolisizmi", person=TESTER_).solution
    assert "На какую сумму" in ask("zayafka qilib berolisizmi", person=TESTER_).solution


def test_invisible_item():
    d = ask("Redmi Note 13 tovar chikmayapti korib bering", person=TESTER_)
    assert "остатка нет нигде" in d.solution
    assert "Какой товар" in ask("tovar korsatmayapti", person=TESTER_).solution


def test_same_person():
    assert same_person("Qo‘Chqorov Azizxon To‘Lqin O‘G‘Li", "KUCHKOROV AZIZKHON TO‘LQIN O‘G‘LI")
    assert not same_person("Karimov Ali Vali", "KARIMOV OLIM VALI") and not same_person("Karimov Ali Vali", "KARIMOV ALI SOBIR")
    assert not same_person("Karimov", "Karimov")


def test_debtor_name_in_the_payment():
    text = "миб 00667~00667 123-карздор Karimov Ali Vali O‘G‘Li (СТИР/ПИНФЛ: 1) дан ундирилган маблағ"
    assert _DEBTOR.search(text)[1].strip() == "Karimov Ali Vali O‘G‘Li"
    assert not _DEBTOR.search("оплата по счёту 15 за товар")


def test_money_from_the_court():
    class Court(StaffDemo):
        rows = []

        def court_receipts(self, start):
            return self.rows
    text = "ON-26/00001 mibga tolov qilibdi puli tushmagan"
    assert "деньги на этом договоре" in ask(text, person=TESTER_).solution
    onec, mine = Court(), Receipt(date(2026, 12, 20), Decimal(44_000), "Qarimov Ali Vali O‘G‘Li")
    onec.rows = [replace(mine, debtor="Aminov Quvondik")]
    assert "в 1С нет. Последнее поступление МИБ: 20.12.2026" in ask(text, person=TESTER_, b=bot(onec)).solution
    onec.rows = [mine]
    assert "не привязано" in ask(text, person=TESTER_, b=bot(onec)).solution
    onec.rows = [replace(mine, orders=("demo-2",))]
    assert "на другой договор" in ask(text, person=TESTER_, b=bot(onec)).solution


def test_payment_landed_on_another_contract():
    class Two(StaffDemo):
        def orders_of(self, client_key, limit=15):
            return list(self._orders.values())

        def payments(self, order):
            return [Payment(date(2026, 12, 20), Decimal(700_000), "UZS")] if order.ref == "demo-2" else super().payments(order)
    d = ask("ON-26/00001 700 000 tolov korinmayapti", person=TESTER_, b=bot(Two()))
    assert "другом договоре этого клиента: ON-26/00002" in d.solution
    assert "другом договоре" not in ask("ON-26/00001 700 000 tolov korinmayapti", person=TESTER_).solution


def test_kopecks_name_the_document_but_overpaid_goes_to_a_person():
    class Cents(StaffDemo):
        left = Decimal("0.47")

        def debt(self, order, today):
            return count_debt(order, self.left, today)
    onec = Cents()
    d = ask("ON-26/00001 yopib bering", person=TESTER_, b=bot(onec))
    assert "приходный кассовый ордер на 0,47 UZS" in d.solution and "Vremennaya kassa" in d.solution
    onec.left = Decimal("-0.60")
    d = ask("ON-26/00001 yopib bering", person=TESTER_, b=bot(onec))
    assert "переплата" in d.solution and "ордер" not in d.solution and "odam" in d.text


def test_shop_is_not_a_seller():
    class Shops(StaffDemo):
        def sellers(self):
            return super().sellers() | {"k1": "Kassa Sayram", "k2": "Karimov Akmal(Qoyliq)"}
    d = ask("ON-26/00001 сайрамдан куйлюга отказиб бериила илтимос", person=TESTER_, b=bot(Shops()))
    assert "→" not in d.solution and "сумма" in d.solution


def test_two_contracts_with_two_sellers():
    d = ask("ON-26/00001 Shahzod Yusupov\nON-26/00002 Karimov Akmal\nshu dogovorlarni shu operatorlar nomiga otkazib berilar", person=TESTER_)
    assert "ON-26/00001: в реализации №0000-015001" in d.solution and "Каримов Акмал → Shahzod Yusupov" in d.solution
    assert "Shahzod Yusupov → Каримов Акмал" in d.solution
    same = ask("ON-26/00001\nON-26/00002\nShahzod Yusupov nomiga otkazib bering", person=TESTER_)
    assert same.solution.count("Shahzod Yusupov") >= 2


def test_model_with_letter_w():
    class Kettles(StaffDemo):
        def products(self):
            return {"a": "Электрочайник Braun WK300WH", "b": "Электрочайник Braun WK5115WH"}

        def stock(self, items):
            return {name: {"Склад Чиланзар": Decimal(3)} for name in items.values()}
    d = ask("Электрочайник Braun WK300WH\nшу товар калькуляторда чикмаябти кошиб берила", person=TESTER_, b=bot(Kettles()))
    assert "WK300WH: есть в Склад Чиланзар 3" in d.solution and "WK5115WH" not in d.solution


# ── цена ──
def price(text, today=date(2026, 12, 27), **changes):
    onec = StaffDemo()
    for name, value in changes.items():
        setattr(onec, name, value)
    return Fixes(onec, Names(onec), today).solve(find(text))


def test_price_change_is_a_plan_for_a_person():
    got = price("ON-26/00001 narxini 5.500.000 qilib berila iltimos")
    text = got.text("ru")
    assert got.state == "план" and "цена сейчас 6 000 000 (Розничная цена (UZS)), нужна 5 500 000" in text and "«Произвольная»" in text
    assert "уже со скидкой" in text  # 1С сумму при произвольной цене не уменьшает
    assert ask("ON-26/00001 narxini 5.500.000 qilib berila iltimos").action == "human"  # бот сам цену не меняет
    assert "нужна 5 700 000" in price("ON-26/00001 ga 300 ming skidka qilib berila").text("ru")  # назвали скидку, а не цену


def test_price_already_right_or_forgotten_in_the_shipment():
    assert price("ON-26/00001 narxini 6.000.000 qilib berila").state == "решено"
    got = price("ON-26/00001 narxini 6.000.000 qilib berila", sold_prices=lambda order: {"i1": (Decimal(5_000_000), "")})
    assert got.state == "план" and "в заказе цена уже 6 000 000, а в реализации 5 000 000" in got.text("ru")


def test_price_of_a_past_month_and_without_a_sum_goes_to_a_person():
    got = price("ON-26/00002 narxini 3.000.000 qilib berila")
    assert got.state == "человек" and "это прошлый месяц" in got.text("ru")
    assert price("ON-26/00001 narxini togirlab berila").state == "человек"


def test_price_asks_which_item():
    onec = StaffDemo()
    deal = onec.deal("ON-26/00001")
    two = replace(deal, lines=deal.lines + [("i4", onec.products()["i4"], Decimal(1))], prices={**deal.prices, "i4": (Decimal(2_000_000), "")})
    gift = replace(deal, lines=two.lines, prices={**deal.prices, "i4": (Decimal(1000), "")})
    assert price("ON-26/00001 narxini 1.900.000 qilib berila", deal=lambda n: two).state == "вопрос"
    assert "Redmi Note 13" in price("ON-26/00001 Redmi Note 13 narxini 1.900.000 qilib berila", deal=lambda n: two).text("ru")
    assert "Galaxy A55" in price("ON-26/00001 narxini 5.900.000 qilib berila", deal=lambda n: gift).text("ru")  # подарок за 1000 сум не в счёт


def test_price_and_places_like_in_the_calculator():
    text = ask("a55 8/256 black narxi qancha").text
    assert "Розничная цена 6 000 000" in text.replace("\xa0", " ") and "12 месяцев предоплата 15% 7 200 000" in text
    assert "Себестоимость бот не показывает" in price("a55 sebesi qancha").text("ru")
    assert [bool(_ON_SHOW.match(x)) for x in ("24 месяцев", "Розничная цена (UZS)", "Розничная цена (USD)", "12 месяцев (IMAN)", "Alif Shop")] == [True, True, False, False, False]


def test_not_every_price_word_is_a_question_about_goods():
    assert find("1с доллар курси нечи турпти хозир?") is None or find("1с доллар курси нечи турпти хозир?").kind != "цена"
    long = "aka sizga excel jadval qilib beraman ozroq vaqt berasiz lekin nima sotgansiz qachon nech pulga hammasini chorshanbaga tayyor buladi"
    assert (find(long).kind if find(long) else "") != "цена"
    assert amounts("ON-26/00001 TTEC 2DK7508S narxi 13 000 so`m") == (Decimal(13000),)


class RealNames(StaffDemo):
    """Названия в том виде, как в 1С: «8/128GB» слитно."""
    NAMES = {"a": "Смартфон Samsung Galaxy A57 5G 8/128GB Gray (Серый)", "b": "Смартфон Samsung Galaxy A57 5G 12/512GB Navy (Синий)",
             "c": "Смартфон Samsung Galaxy A57 5G 8/128GB (RDU Макет) Navy (Синий)", "d": "Защитное стекло для Samsung Galaxy A57 5G (OG-ESD-GLASS)",
             "e": "Смартфон iPhone 17 Pro 256GB Silver (Серый)", "f": "Смартфон iPhone 11 Pro 256 GB Green", "g": "Смартфон iPhone 17 Pro 1TB Silver (Серый)"}

    def products(self):
        return self.NAMES

    def stock(self, items):
        return {name: {"Qoyliq": Decimal(2)} for name in items.values()}

    def prices(self, item):
        return [("24 месяцев", Decimal(9_000_000))]


@pytest.mark.parametrize("text, found", [("a57 8/128 narxi qancha", "a"), ("a57 8/128gb narxi qancha", "a"), ("galaxy a57 12/512 narxi qancha", "b"), ("a57 narxi qancha", "ab"),
                                         ("iphone 17 pro 256 narxi qancha", "e"), ("iphone 17 pro 1tb narxi qancha", "g"), ("iphone 11 pro 256gb narxi qancha", "f"),
                                         ("iphone 16 pro 256 narxi qancha", ""), ("a57 8/256 narxi qancha", ""), ("a57 8/128 2 ta narxi qancha", "a")])
def test_model_is_found_as_people_write_it(text, found):
    onec = RealNames()
    names = Names(onec)
    names.load()
    got = Fixes(onec, names, date(2026, 12, 27)).solve(find(text))
    assert {values["name"] for key, values in got.lines if key == "fix_real_where"} == {onec.NAMES[x] for x in found}


# ── виды просьб из всей переписки с 2023 года (27.12.2026) ──
@pytest.mark.parametrize("text, kind", [
    ("ON-26/00001 / пулини киритиб куйила", "внести"), ("ON-26/00001 шу договорга пул киритиб берила", "внести"),
    ("🟢 Новый платёж / Сумма: 3 099 000.0 сум / QR: Sergeli / Платёж №: Q5G28 / ON-26/00001 / шу договорга толов", "внести"),
    ("ON-26/00001 шуни бош туловини олиб берила илтимос", "договор"), ("6 oyga ozgartrish kere adashib 12 oy bobketka", "договор"),
    ("123.5 mln\nbormi?", "пришла"), ("-13.280$ борми?", "пришла"), ("pulini kiritib qoyila", "внести"), ("To`lovini o`tkazib qo`yila iltimos", "внести"),
    ("ON-26/00001 iltimos shuni соглашения сини Uzum nasiya qilib bering", "договор"), ("ON-26/00001 иман килиб беринг", "договор"),
    ("контр агент керак ООО ABT", "клиент"), ("шу закази ПДФ вариантини ташаб беролисзми?", "документ"), ("Dogovorda skida sanalmayapti", "цена"),
    ("QN-26/00001 / 2 286 000 / shuni narxini 4 950 000 qilib berin tolov qilib bogan", "цена"), ("Shahboz aka zakazdan chiqib turin", "выйти"),
    ("bez predoplata bolishi keregidi dogovor", "договор"), ("QN-26/00001 prodovesi ozgartirib berolislami Karimovga", "продавец"),
    ("Axmedov Husan / Vitaliy Kidanov / Shularni 1cga qoshib berolisizlarmi? / Sotuvchi qilib", "сотрудник"),
    ("QV-26/00001 / realizatsiyasini otmen qilib bering", "отмена"), ("endi 11 oyga 142 mingdan chiqish kere", "договор"),
    ("faqat xolodilnik bovoti qolgan narsalari vozvrat bolmayapti", "отмена"), ("akciya ishlamayapti, to'g'irlab berin iltimos", "цена"),
    ("A05 o'rniga A05s prixod qivoribsilar / to'g'irlab bevorilar", "приёмка"),
    ("ON-26/00001 / Realizatsiyada Prodoves Karimov", "продавец"), ("сотувчини кошиш кере 1сда йок экан", "сотрудник"),
    ("ON-26/00001 / dostavka pulini qowb berin 70 000", "доставка"), ("пулни кайтариш керак акала клиент сайт оркали тулов килган", "отмена"),
    ("Ока падарка кошиш есдан чикиб копт / Шуни кошиб берин", "договор"), ("bulaga gif box qowmasdan bervoriman / iltimos qowib berolislami", "договор"),
    ("ma-26/00001 shu dogovorda bez peredoplata bop qoldi shuni 1 oy orqaga otkazib berin oka", "договор"), ("контор агент очиб берила", "клиент"),
    ("353917356136794 / wu imeikali tavar qatdaligini korib berolismi", "найти"), ("шу модель кимни сток турибди", "найти"),
    ("Фен Philips BHD274 шу маликада резервда турибди куриб берила кайси договорда", "найти"), ("шуни сумга отказиб беринг", "валюта"), ("12 255 курс", "валюта"),
    ("маликадан оформит килиш керак / Смартфон Honor X7d 6/128GB Gold", "оформить"), ("отчет ташаберинг илтимос", "отчёт"), ("Пожалуйста удалите этот договор", "отмена")])
def test_requests_from_the_whole_history(text, kind):
    assert find(text.replace(" / ", "\n")).kind == kind


def test_one_word_in_two_spellings():
    for a, b in (("тугирлаб", "тўғирлаб"), ("тулов", "тўлов"), ("кушиб", "қўшиб"), ("узгартириб", "ўзгартириб"), ("булмади", "бўлмади"), ("куйинг", "қўйинг")):
        assert plain(a) == plain(b), (a, b)
    assert plain("куйлик") != plain("койлик") and plain("буларга") == "bularga"  # магазин и «этим» не трогаем


def test_story_is_not_a_question_about_data():
    for text in ("бу кеча 1с ишламаганиди, болди продажа кивордим.", "Eskilariga qaytadan to`g`irlangan schot faktura yubordik", "касса киритишда наличка беришкан экан улар"):
        assert ask(text).action == "human", text


def test_number_alone_and_photo_are_counted_apart():
    decided = ask("ON-26/00001")
    assert Watcher._label("ON-26/00001", decided) == "только номер заказа, без просьбы"
    assert Watcher._label("что с заказом ON-26/00001?", ask("что с заказом ON-26/00001?")) == "вопрос: заказы"


def test_closing_the_till_is_not_closing_a_contract():
    for text in ("Yoq bugun 1 ta qilib yopaman oka", "оша куни касса йопуди", "bulani hammasini usta bilan yopib yuborganmiz"):
        assert not (find(text) and find(text).kind == "закрыть"), text
    for text in ("ON-26/00001 yopip bering", "shuni yopib bervoring iltimos", "shu dogovor yopilmayapti nega"):
        assert find(text).kind == "закрыть", text


def test_scraps_are_not_questions_about_sales_or_stock():
    for text in ("qilindi prodaja", "Да складда", "AKALA BOB QOMADIMI YANDEX KELDIDE KUTIB QOOLDILA", "prodaja kimoxchiman"):
        assert ask(text).action == "human", text


# ── отмена бывает шести видов (номера и суммы выдуманы) ──
@pytest.mark.parametrize("text, what", [
    ("ON-26/00001 шуни возврат киб берила товар кайтган", "товар"), ("ON-26/00001 shu dogovorni otmen qilib bering iltimos", "товар"),
    ("ON-26/00001 / shuni vz qib bering tovar skladda", "товар"), ("ON-26/00001 / асалому алайкум доставка суммасини учириб берила / возврат бовоти", "доставка"),
    ("ON-26/00001 / shu zakazdan dostavkani o'chirib bering / vozvrat qilish kerak", "доставка"), ("ON-26/00001 / куп пул йечилган экан шуни кайтарворийлик", "деньги"),
    ("ON-26/00001 / 126 000,00 коп толанган / кайтариб берила илтимос", "деньги"), ("ON-26/00001 / 266.000 tolov nat otmen qilib berila", "оплата"),
    ("ON-26/00001 / shuni tolovini otmen qilib bering / qaytadan otkazaman", "оплата"), ("ON-26/00001 / nal qilmoqchi edik karta qvoriman otmen qilib berila", "оплата"),
    ("ON-26/00001 / 250,000 iltimos otmen qvorila", "оплата"), ("ON-26/00001 roznichniy narxini qaytarib bering", "товар")])
def test_kinds_of_cancel(text, what):
    from agent.fixes import amounts, plain
    from agent.returns import job
    assert job(plain(text), amounts(text)) == what
