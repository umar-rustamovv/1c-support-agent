import re
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

import phrases
from agent.bot import Bot
from agent.config import KNOWLEDGE
from agent.fixes import amounts, find
from agent.knowledge import Knowledge
from agent.names import Names
from agent.onec import DemoOneC, NoOneC, OneCError, count_debt
from agent.onec_staff import StaffDemo
from agent.staff import RIGHTS, Person
from agent.store import Store
from agent.texts import say
from agent.understand import FILE, Understanding
from agent.words import language, latin, period, stems

TODAY = date(2026, 12, 25)
ALL = Person(1, "Акмал Каримов", frozenset(RIGHTS))


def bot(onec=None, knowledge=KNOWLEDGE, phone=""):
    made = Bot(onec or StaffDemo(), Store(":memory:"), Knowledge(knowledge), today=lambda: TODAY)
    if phone:
        made.store.update_chat(1, phone=phone)
    return made


def ask(question, *earlier, person=ALL, b=None):
    return (b or bot())._decide(question, [("user", text) for text in earlier], 1, person)


# ── понимание ──
@pytest.mark.parametrize("file", ["новые_фразы.txt", "новые_фразы_2.txt", "новые_фразы_3.txt"])
def test_new_phrases(file):
    wrong, total = phrases.check(file)
    assert len(wrong) <= total * 0.06, wrong
    # Непонятое уходит человеку. Ответ не на тот вопрос хуже, таких быть не должно.
    assert [w for w in wrong if not w[2].startswith("human")] == []


def test_names_in_any_alphabet_and_case():
    names = Names(StaffDemo())
    for word in ("Акмал", "akmal", "Акмалнинг", "Акмала", "Akmalga"):
        assert list(names.seller([latin(word)])[0]) == ["s1"], word
    for word in ("Шахзод", "Shaxzod", "Шаҳзодни", "shahzodning"):
        assert list(names.seller([latin(word)])[0]) == ["s2"], word
    assert list(names.seller(["nilufr"])[0]) == ["s3"] and names.seller(["nilufr"], fuzzy=False)[0] == {}
    assert set(names.seller(["rahimova"])[0]) == {"s3", "s4"} and list(names.seller(["rahimova", "dilnoza"])[0]) == ["s4"]


def test_names_survive_1c_failure():
    onec = StaffDemo()
    names = Names(onec)
    names.load()

    def broken():
        raise OneCError("нет связи")
    onec.sellers, names._until = broken, {}
    assert "s1" in names.sellers()


def test_products_never_almost_match():
    names = Names(StaffDemo())
    assert set(names.products(["a55"])[0]) == {"i1", "i2"} and set(names.products(["iphone15"])[0]) == {"i3"}
    assert names.products(["a55", "12/256"])[0] == {}  # такой памяти нет: не подсовываем 8/256


@pytest.mark.parametrize("text, start, end", [
    ("вчера", (12, 24), (12, 24)), ("бугунги", (12, 25), (12, 25)), ("позавчера", (12, 23), (12, 23)),
    ("за неделю", (12, 21), (12, 25)), ("o'tgan hafta", (12, 14), (12, 20)), ("прошлый месяц", (11, 1), (11, 30)),
    ("shu oyda", (12, 1), (12, 25)), ("за 7 дней", (12, 19), (12, 25)), ("20.12", (12, 20), (12, 20)), ("5-dekabr", (12, 5), (12, 5)),
    ("с 1 по 15 декабря", (12, 1), (12, 15)), ("01.12-10.12", (12, 1), (12, 10)), ("за ноябрь", (11, 1), (11, 30)), ("в мае", (5, 1), (5, 31)), ("5 мая", (5, 5), (5, 5))])
def test_period(text, start, end):
    found = period(text, TODAY)
    assert found and (found[0], found[1]) == (date(2026, *start), date(2026, *end))


def test_not_a_period():
    for text in ("a55 8/256", "ON-26/00001", "iphone 15 pro", "сколько продала Майя", "mayli", "32.13"):
        assert period(text, TODAY) is None, text


def test_language():
    assert [language(x) for x in ("сколько продал", "nechta bor", "қанча", "канча колди", "skolko prodal")] == ["ru", "uz_latn", "uz_cyrl", "uz_cyrl", "ru"]
    assert language("ON-26/00001", "uz_latn") == "uz_latn"
    assert "karimov" in stems("karimova")


# ── ответы ──
def test_sales_of_one_seller():
    d = ask("сколько продал Акмал вчера")
    assert (d.action, d.topic, d.text) == ("reply", "продажи", "Продажи, 24.12.2026\nКаримов Акмал: 3 шт, заказов 2, 1 800 USD")


def test_unknown_seller_is_not_replaced_by_total():
    assert ask("сколько продал Жасур").text == "Не нашёл в 1С продавца «Жасур». Проверьте имя."


def test_same_surname_shows_both():
    text = ask("продажи Рахимовой").text
    assert "Рахимова Нилуфар: 1 шт" in text and "Рахимова Дилноза: продаж нет" in text


def test_product_in_sales_is_not_ignored():
    assert "2 шт" in ask("сколько А55 продал Акмал").text and "товар «a55»" in ask("сколько А55 продал Акмал").text


def test_my_sales():
    assert "Каримов Акмал: 3 шт" in ask("мои продажи").text
    assert "Не нашёл вас" in ask("мои продажи", person=Person(1, "Бухгалтерия", frozenset(RIGHTS))).text


def test_follow_up_questions():
    assert "24.12.2026" in ask("а вчера?", "сколько продал Акмал").text and "Каримов Акмал" in ask("а вчера?", "сколько продал Акмал").text
    text = ask("а Шахзод?", "сколько продал Акмал вчера").text
    assert "Shahzod Yusupov" in text and "24.12.2026" in text and "Каримов" not in text
    assert ask("ON-26/00001", "какой долг?").topic == "долг"
    assert ask("ON-26/00001").topic == "заказы"
    assert ask("а долг?", "что с заказом ON-26/00001").topic == "долг"


def test_two_questions_in_one_message():
    d = ask("курс доллара какой\nесть а55?")
    assert "12 118,35" in d.text and "Чиланзар 4 шт" in d.text


def test_half_understood_goes_to_human():
    d = ask("долг по ON-26/00001\nи принтер у нас совсем сломался")
    assert d.action == "human" and "4 000 000 UZS" in d.text and "часть" in d.reason


def test_bot_never_promises_changes_in_1c():
    for text in ("проведите ON-26/00001", "ON-26/00001 ni o'chirib bering", "что с заказом ON-26/00001\nисправьте цену"):
        assert ask(text).action == "human", text


def test_card_does_not_say_no_when_not_read():
    text = ask("что с заказом ON-26/00001").text
    assert "Продавец: Каримов Акмал" in text and "Возврат: нет" in text and "Эквайринг: 1С не дала проверить" in text


def test_every_answer_works_in_every_language():
    for kind, texts in {"продажи": ("кто сколько продал", "kim qancha sotdi", "ким қанча сотди"), "склад": ("есть а55", "a55 bormi", "а55 қолдими"),
                        "долг": ("долг ON-26/00002", "ON-26/00002 qarzi", "ON-26/00002 қарзи"), "закупки": ("приход от Tech Trade", "Tech Trade prixodi keldimi", "Tech Trade приход келдими")}.items():
        got = [ask(text) for text in texts]
        assert [d.topic for d in got] == [kind] * 3 and [d.language for d in got] == ["ru", "uz_latn", "uz_cyrl"], texts
        assert len({d.text for d in got}) == 3 and not any("{" in d.text for d in got)


# ── права ──
QUESTIONS = {"продажи": "кто сколько продал", "заказы": "что с заказом ON-26/00001", "склад": "есть а55", "закупки": "приход от Tech Trade"}


def test_right_opens_only_its_section():
    for right in RIGHTS:
        for need, question in QUESTIONS.items():
            text = ask(question, person=Person(1, "Али", frozenset({right}))).text
            assert ("нет доступа" in text) == (need != right), (right, need, text)


def test_stranger_gets_no_company_data():
    for question in QUESTIONS.values():
        d = ask(question, person=None)
        assert d.action == "human" and not d.text or "контакт" in d.text, (question, d)
    assert ask("курс доллара", person=None).action == "human"


def test_client_sees_only_own_order():
    b = bot(phone=DemoOneC.PHONE)
    assert "4 000 000 UZS" in ask("долг ON-26/00001", person=None, b=b).text
    foreign, missing = (ask(f"долг {n}", person=None, b=b).text.replace(n, "") for n in ("ON-26/00002", "ON-26/00003"))
    assert foreign == missing and "UZS" not in foreign  # по ответу нельзя узнать, есть ли такой заказ
    assert ask("долг ON-26/00004", person=None, b=b).action == "human"  # перебор номеров останавливается


def test_contact_answers_previous_question():
    b = bot()
    assert "контакт" in ask("долг ON-26/00001", person=None, b=b).text
    b.store.update_chat(1, phone=DemoOneC.PHONE)
    assert "4 000 000 UZS" in ask("[прислал свой контакт, телефон подтверждён]", "долг ON-26/00001", "[прислал контакт]", person=None, b=b).text


# ── знания и обучение ──
def test_knowledge(tmp_path):
    (tmp_path / "a.md").write_text("В: Какой у вас график работы?\nО: С 9 до 18\n\nВ: Есть ли доставка?\nО:\n", encoding="utf-8")
    b = bot(knowledge=tmp_path)
    assert ask("какой график работы", b=b).text == "С 9 до 18"
    assert "ответ не вписан" in ask("доставка есть?", b=b).reason


def test_teaching(tmp_path):
    b = bot()
    path = tmp_path / "фразы.txt"
    path.write_text(FILE.read_text(encoding="utf-8"), encoding="utf-8")
    b.mind = Understanding(b.names, b.knowledge, path)
    question = "чо там по выторгу у Акмала вчера"
    assert ask(question, b=b).action == "human"
    assert b.teach(question, "продажи") and "akmal" not in path.read_text(encoding="utf-8")[-80:].lower()
    assert ask("чо там по выторгу у Шахзода", b=b).topic == "продажи"
    assert b.teach("что угодно", "нет такой темы") == "" == b.teach("ON-26/00001", "долг")


def test_1c_failure_goes_to_human():
    onec = StaffDemo()

    def broken(*_):
        raise OneCError("нет связи с 1С")
    onec.usd_rate = broken
    d = ask("курс доллара", b=bot(onec))
    assert (d.action, d.text) == ("human", "") and "нет связи" in d.reason


def test_works_before_1c_is_connected():
    b = bot(NoOneC())
    assert "помощник" in ask("вы бот?", b=b).text and ask("привет", b=b).action == "reply"
    d = ask("сколько продали сегодня", b=b)
    assert d.action == "human" and "1С не подключена" in d.reason


def test_remembers_order_through_small_talk():
    talk = ["что с заказом ON-26/00001", "спасибо", "ок", "понял"]
    d = ask("а оплаты?", *talk)
    assert d.topic == "платежи" and "ON-26/00001" in d.text


def test_ok_is_not_white():
    mind = bot().mind
    assert mind.ask("ок", TODAY).kind == "спасибо"
    assert "vhite" in mind.ask("oq a55 bormi", TODAY).rest + mind.ask("oq a55 bormi", TODAY).items + tuple(
        latin(word) for word in mind.ask("oq a55 bormi", TODAY).rest)


class BigBase(StaffDemo):
    """Как в настоящей базе: много обычных слов в названиях товаров и много тёзок."""

    def products(self):
        return super().products() | {f"g{n}": name for n, name in enumerate((
            "Принтер Canon LBP6030", "Printer Epson L3250", "Terminal PAX", "Kamera Hikvision", "Чехол для телефона", "Терминал чековый", "Камера для магазина", "Свет настольный LED",
            "Ключи гаечные", "Стулья офисные", "Номер на дверь"))}

    def sellers(self):
        return super().sellers() | {f"old{n}": f"Акмал Бывший{n}" for n in range(12)}


def test_ordinary_words_are_not_stock_questions():
    b = bot(BigBase())
    for text in ("у меня принтер сломался", "клиент ругается что телефон греется", "сегодня магазин откроется позже", "у нас свет отключили",
                 "terminal chek chiqarmayapti", "камера в магазине не пишет", "клиент хочет поменять чехол", "ключи от кассы у кого",
                 "кто сегодня закрывает магазин", "подскажите номер телефона бухгалтера", "когда привезут стулья в магазин"):
        assert ask(text, b=b).action == "human", (text, ask(text, b=b).text)
    for text in ("есть чехол?", "принтер canon", "есть принтеры?", "a55"):
        assert ask(text, b=b).topic == "склад", text


def test_namesakes_who_do_not_sell_are_dropped():
    assert ask("сколько продал Акмал вчера", b=bot(BigBase())).text == "Продажи, 24.12.2026\nКаримов Акмал: 3 шт, заказов 2, 1 800 USD"


def test_case_for_a55_is_not_a55():
    onec = StaffDemo()
    everything = onec.products() | {"c1": "Чехол для Samsung Galaxy A55 (черный)", "c2": "Чехол для Honor X9", "c3": "Защитное стекло A55"}
    onec.products = lambda: everything
    names = Names(onec)
    assert set(names.products(["a55"])[0]) == {"i1", "i2"}
    assert set(names.products(["chehol", "a55"])[0]) == {"c1"}
    assert set(names.products(["honor"])[0]) == {"c2"}  # самого телефона нет: показываем, что есть


# ── просьбы исправить в 1С ──
TESTER_ = Person(1, "Умар", frozenset({*RIGHTS, "тест"}))


@pytest.mark.parametrize("text, kind", [
    ("ON-26/00001 / shu zakazdagi sotuvchini almashtirib berila / Turakulov Bekzod / kassaga urilib ketibdi", "продавец"),
    ("SA-26/00197 / ШУ ДОГОВОРГА ПРОДАВЕЦ УЗГАРТИРИБЕРИН / Turakulov Bekzod", "продавец"),
    ("ассалом алейкум шу договорни shorustamova shaxzoda га отказиб берила ON-26/00001", "продавец"),
    ("MA-26/01258 shu zakaz realizatsiyadagi sotuvchini Nabijon Abdullayevga ozgartirib bering", "продавец"),
    ("ON-25/12008 yopip bering iltimos", "закрыть"), ("0.95 so`m qolgan / yopvorila ON-26/00557", "закрыть"), ("0,07 / ON-25/04596 / йопвориш кере", "закрыть"),
    ("shu zakazni realizatsiya qilib berishga yordam berizlar", "реализация"), ("ассалому алейкум / реализация бомаяпти / через иман", "реализация"),
    ("ШУНИ РЕАЛИЗАЦИЯ КИБЕРИН", "реализация"), ("QQ-26/01554 / narxini 13 min qilib realizatsiya qilib berila", "реализация"),
    ("ON-26/03416 klent tolov qilgan lekin tushmagan", "оплата"), ("KLENT btsga borib 80 ming to'lov qilib opketgan lekin puli ko'rinmayotgan ekan ON-26/07875", "оплата"),
    ("ON-26/01648 bu shartnomadagi 400 000somni ON-26/08042 bunga otkazish kk", "перенос"),
    ("QQ-26/01556 / Shu zakazdagi summani otmen qvorila", "отмена"), ("ON-26/08613 шуни возврат киб берила товар кайтган", "отмена"),
    ("MA-25/01288 togilab berin", "уточнить"), ("wuni realizatsiya qivoring ON-26/00001", "реализация"),
    ("сколько продал Акмал вчера", None), ("что с заказом ON-26/00001", None), ("ON-26/00001 oplata tushdimi", None), ("assalomu alaykum", None),
    ("маши выямкани очириб кассани йопиб беринг", "касса"), ("a55 bormi", None), ("магазин ёпилди", None)])
def test_requests_from_real_chats(text, kind):
    wish = find(text.replace(" / ", "\n"))
    assert (wish.kind if wish else None) == kind


def test_amounts():
    assert amounts("705,000m") == (705000,) and amounts("Сумма: 2 644 000.0 сум") == (2644000,) and amounts("8.928.000") == (8928000,)
    assert amounts("80 ming to'lov") == (80000,) and amounts("ON-26/07885 350769533428286 0,07") == ()


def test_change_seller():
    d = ask("ON-26/00001\nshuni sotuvchini Shahzod Yusupovga ozgartirib bering", person=TESTER_)
    assert d.action == "reply" and "№0000-015001" in d.text and "Каримов Акмал → Shahzod Yusupov" in d.text and d.text.startswith("🧪")
    assert "allaqachon" in d.text or "turibdi" in ask("ON-26/00001 sotuvchini Karimov Akmalga ozgartirib bering", person=TESTER_).text
    old = ask("ON-26/00002 продавца сменить на Каримов Акмал, продавец неправильный, kerak", person=TESTER_)
    assert "прошлый месяц" in old.solution
    who = ask("ON-26/00001 sotuvchini almashtirib bering", person=TESTER_)
    assert "qaysi sotuvchiga" in who.text
    two = ask("ON-26/00001 sotuvchini Rahimovaga almashtirib bering", person=TESTER_)
    assert "Рахимова Дилноза, Рахимова Нилуфар" in two.text


def test_answer_to_the_question_keeps_the_request():
    b = bot()
    first = b._decide("ON-26/00001 sotuvchini almashtirib bering", [], 1, TESTER_)
    history = [("user", "ON-26/00001 sotuvchini almashtirib bering"), ("assistant", first.text), ("user", "Shahzod Yusupov")]
    assert "→ Shahzod Yusupov" in b._decide("Shahzod Yusupov", history, 1, TESTER_).text
    history = [("user", "sotuvchini Shahzod Yusupovga almashtirib bering"), ("assistant", say("uz_latn", "need_order")), ("user", "ON-26/00001")]
    assert "→ Shahzod Yusupov" in b._decide("ON-26/00001", history, 1, TESTER_).text


def test_close_contract():
    class Cents(StaffDemo):
        left = Decimal("0.95")

        def debt(self, order, today):
            return count_debt(order, self.left, today)
    onec = Cents()
    text = "ON-26/00001 yopip bering"
    assert "yopsa bo'ladi" in ask(text, person=TESTER_, b=bot(onec)).text
    onec.left = Decimal(0)
    assert "qoldiq 0" in ask(text, person=TESTER_, b=bot(onec)).text
    onec.left = Decimal(500_000)
    assert "hali erta" in ask(text, person=TESTER_, b=bot(onec)).text


def test_realization():
    class Fresh(StaffDemo):
        have, status = {}, True

        def deal(self, number):
            return replace(super().deal(number), shipments=[], posted=self.status)

        def stock(self, items):
            return {name: self.have for name in items.values()} if self.have else {}
    onec = Fresh()
    text = "ON-26/00001 realizatsiya bomayapti"
    onec.have = {"Склад Чиланзар": Decimal(2)}
    assert "qilsa bo'ladi" in ask(text, person=TESTER_, b=bot(onec)).text
    onec.have = {"Склад Сергели": Decimal(2)}
    d = ask(text, person=TESTER_, b=bot(onec))
    assert "hisob bo'yicha yo'q" in d.text and "Склад Сергели" in d.text and "Buni odam hal qiladi" in d.text
    assert "sotilgan" in ask(text + " 350000000000001", person=TESTER_, b=bot(onec)).text
    onec.status = False
    assert "Avval buyurtmani" in ask(text, person=TESTER_, b=bot(onec)).text
    assert "realizatsiya bor" in ask(text, person=TESTER_).text


def test_payment_not_seen():
    assert "1C da bor, 05.12.2026" in ask("ON-26/00001 500 000 tolov korinmayapti", person=TESTER_).text
    d = ask("ON-26/00001 700 000 tolov korinmayapti", person=TESTER_)
    assert "700 000 to'lov 1C da yo'q" in d.text and "oxirgi to'lovlar" in d.text


def test_who_sees_the_solution():
    """Чужой ничего не видит, сотрудник видит только готовый ответ, решение уходит в рабочий чат."""
    text = "ON-26/00001 sotuvchini Shahzod Yusupovga ozgartirib bering"
    stranger, worker = ask(text, person=None), ask(text)
    for d in (stranger, worker):
        assert d.action == "human" and d.text == "" and "Каримов Акмал → Shahzod Yusupov" in d.solution
    seen = ask("ON-26/00001 500 000 tolov korinmayapti")
    assert seen.action == "reply" and not seen.text.startswith("🧪")
    assert ask("ON-26/00001 500 000 tolov korinmayapti", person=None).action == "human"
    assert ask("ON-26/00001 500 000 tolov korinmayapti", person=Person(1, "А", frozenset({"склад"}))).action == "human"


def test_order_with_greeting_does_not_crash():
    assert "ON-26/00001" in ask("ON-26/00001 / Ассалому аллайкум, шу ака").text
    assert ask("Фарход ака").action == "human" and ask("Акмал", "сколько продал вчера").topic == "продажи"


def test_only_two_files_can_write_to_1c():
    """1С меняют только doing.py (продавец) и epos.py (выключатель). Бот их не вызывает: только команда человека."""
    from pathlib import Path
    import agent
    for file in Path(agent.__file__).parent.glob("*.py"):
        text = file.read_text(encoding="utf-8")
        imports = re.findall(r"^\s*(?:from|import)\s.*\b(?:doing|epos)\b", text, re.M)
        assert not imports or file.name in ("__main__.py", "doing.py"), file
        if file.name not in ("doing.py", "epos.py"):
            assert not re.search(r"\.(?:post|patch|put|delete|request)\(", text.replace("store.put(", "").replace("store.get(", "")), file
    writes = (Path(agent.__file__).parent / "epos.py").read_text(encoding="utf-8")
    assert writes.count(".request(") == 1 and writes.count('"PATCH"') == 1 and "Document_" not in writes
