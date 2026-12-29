from datetime import date
from decimal import Decimal

import pytest

from agent.onec import OneC, OneCError, Order, count_debt, phone_key

TODAY = date(2026, 12, 25)


def order(*stages):
    return Order("r", "ON-26/1", date(2026, 1, 1), Decimal(300), "UZS", "c", tuple(stages))


def test_debt_partly_paid_stage_and_payment_due_today():
    o = order((date(2026, 11, 1), Decimal(100)), (TODAY, Decimal(100)), (date(2027, 1, 25), Decimal(100)))
    d = count_debt(o, Decimal(240), TODAY)  # оплачено 60
    assert (d.paid, d.overdue, d.overdue_days) == (60, 40, 54)
    assert (d.next_date, d.next_amount) == (TODAY, 100)  # сегодняшний платёж ещё не просрочен


def test_debt_closed():
    d = count_debt(order((date(2026, 11, 1), Decimal(300))), Decimal(0), TODAY)
    assert (d.overdue, d.next_date) == (0, None)


class Answer:
    ok, status_code, encoding = True, 200, ""

    def __init__(self, rows):
        self.rows = rows

    def json(self):
        return {"value": self.rows}


class Session:
    def __init__(self, tables):
        self.tables, self.urls = tables, []

    def get(self, url, timeout):  # других методов нет: запись в 1С упала бы
        from urllib.parse import unquote
        self.urls.append(unquote(url))
        entity = self.urls[-1].split("odata/")[1].split("?")[0].split("(")[0]
        return Answer(self.tables.get(entity, []))


def onec(**tables):
    source = OneC("https://erp.example/odata/", "u", "p")
    source.session = Session(tables)
    return source


ROW = {"Ref_Key": "r1", "Number": "ON-26/02747 ", "Date": "2026-09-05T10:00:00", "СуммаДокумента": 300,
       "Валюта_Key": "uzs", "Контрагент_Key": "c1", "ЭтапыГрафикаОплаты": [
           {"ДатаПлатежа": "2026-10-05T00:00:00", "СуммаПлатежа": 300}, {"ДатаПлатежа": "0001-01-01T00:00:00", "СуммаПлатежа": 5}]}


def test_onec_reads_order_debt_and_phones():
    source = onec(**{
        "Document_ЗаказКлиента": [ROW], "Catalog_Валюты": [{"Ref_Key": "uzs", "Description": "UZS"}],
        "AccumulationRegister_РасчетыСКлиентами_RecordType": [
            {"RecordType": "Receipt", "Active": True, "Сумма": 300}, {"RecordType": "Expense", "Active": True, "Сумма": 100},
            {"RecordType": "Expense", "Active": False, "Сумма": 50}],
        "Catalog_Контрагенты": [{"Партнер_Key": "p1", "КонтактнаяИнформация": [
            {"Тип": "Телефон", "Представление": "+998 (90) 123-45-67, 93 555 55 55"}, {"Тип": "Адрес", "Представление": "1234567890"}]}],
        "Catalog_Партнеры": [{"КонтактнаяИнформация": [{"Тип": "Телефон", "НомерТелефона": "998971112233"}]}],
    })
    found = source.order("ON-26/02747")
    assert (found.number, found.currency, len(found.stages)) == ("ON-26/02747", "UZS", 1)
    assert source.debt(found, TODAY).remaining == 200
    assert source.phones("c1") == {"901234567", "935555555", "971112233"}
    assert any("cast(guid'r1', 'Document_ЗаказКлиента')" in url for url in source.session.urls)


def test_onec_does_not_guess():
    assert onec(**{"Document_ЗаказКлиента": [ROW, ROW]}).order("ON-26/02747") is None  # номер повторился
    assert onec().debt(order(), TODAY) is None  # нет движений: это не «долга нет»
    with pytest.raises(OneCError):
        OneC("http://erp.example/", "u", "p")


def test_phone_key():
    assert phone_key("+998 90 123-45-67") == phone_key("901234567") == "901234567"
    assert phone_key("12345") == ""
