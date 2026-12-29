from datetime import date
from decimal import Decimal

import pytest

from agent.onec import OneCError
from agent.onec_staff import StaffOneC, TooMany, _spellings
from agent.staff import RIGHTS, Staff, parse
from test_onec import Session

D = date(2026, 12, 25)


def test_list_mistakes_never_give_access():
    people, errors = parse("# пример\n1; Али; заказы, склад\n2; Вали; всё\n3; Без прав;\n4; Опечатка; заказ\nабв; X; всё\n1; Дубль; всё\n")
    assert {k: set(p.rights) for k, p in people.items()} == {1: {"заказы", "склад"}, 2: set(RIGHTS)}
    assert len(errors) == 4


def test_no_file_means_no_access(tmp_path):
    assert Staff(tmp_path / "нет.txt").people() == {}


def onec(fail=(), **tables):
    source = StaffOneC("https://erp.example/odata/", "u", "p")
    source.session = Session(tables)
    real = source.get

    def get(entity, **params):
        if any(entity.startswith(name) for name in fail):
            raise OneCError("нет прав")
        return real(entity, **params)
    source.get = get
    return source


ORDER = {"Ref_Key": "r1", "Number": "ON-26/02747", "Date": "2026-12-05T10:00:00", "СуммаДокумента": 300, "Posted": False,
         "Контрагент_Key": "c1", "Соглашение_Key": "s1", "Склад_Key": "w1", "Товары": [
             {"Номенклатура_Key": "i1", "Количество": 2, "Цена": 150}, {"Номенклатура_Key": "i2", "Количество": 1, "Отменено": True}]}
SALE = {"Ref_Key": "sale1", "Number": "0000-1", "Date": "2026-12-06T10:00:00", "СуммаДокумента": 300, "Posted": True}
REGISTER = "AccumulationRegister_ВыручкаИСебестоимостьПродаж_RecordType"


def test_card_links():
    source = onec(fail=["Document_ОперацияПоПлатежнойКарте"], **{
        "Document_ЗаказКлиента": [ORDER], "Document_РеализацияТоваровУслуг": [SALE],
        "Catalog_Номенклатура": [{"Ref_Key": "i1", "Description": "Телефон"}],
        "Catalog_Контрагенты": [{"Ref_Key": "c1", "Description": "Каримов"}],
        REGISTER: [{"Менеджер_Key": "m1"}, {"Менеджер_Key": "m1"}],
        "Catalog_Пользователи": [{"Ref_Key": "m1", "Description": "Акмал"}]})
    card = source.card("ON-26/02747")
    assert (card.posted, card.client, card.sellers, len(card.lines), card.lines[0].name) == (False, "Каримов", ["Акмал"], 1, "Телефон")
    assert (len(card.shipments), card.returns, card.acquiring) == (1, [], None)  # None: не прочитано, это не «нет»
    urls = "\n".join(source.session.urls)
    assert "ЗаказКлиента eq cast(guid'r1', 'Document_ЗаказКлиента')" in urls
    assert "ДокументРеализации eq cast(guid'sale1', 'Document_РеализацияТоваровУслуг')" in urls


def test_stock_adds_up_by_place_and_reads_register_once():
    keys = [{"Ref_Key": f"k{n}", "Номенклатура_Key": "i1", "МестоХранения": place, "МестоХранения_Type": "StandardODATA.Catalog_Склады"}
            for n, place in enumerate(("w1", "w1", "w2"))]
    source = onec(**{
        "Catalog_КлючиАналитикиУчетаНоменклатуры": keys,
        "Catalog_Склады": [{"Ref_Key": "w1", "Description": "Чиланзар"}, {"Ref_Key": "w2", "Description": "Юнусабад"}],
        "AccumulationRegister_СебестоимостьТоваров/Balance": [
            {"АналитикаУчетаНоменклатуры_Key": f"k{n}", "КоличествоBalance": q} for n, q in enumerate((3, 2, 0))]})
    items = {"i1": "A55 Black", "i2": "A55 Blue"}
    assert source.stock(items) == source.stock(items) == {"A55 Black": {"Чиланзар": Decimal(5)}}
    assert sum("СебестоимостьТоваров" in url for url in source.session.urls) == 1


def test_sales_subtract_returns_and_filter_items():
    def row(seller, key, qty, total, order):
        return {"Менеджер_Key": seller, "АналитикаУчетаНоменклатуры_Key": key, "Количество": qty, "СуммаВыручки": total, "ЗаказКлиента": order}
    source = onec(**{REGISTER: [row("m1", "k1", 2, 500.5, "o1"), row("m1", "k2", 1, 100, "o1"), row("m1", "k1", -1, -250, "o0"), row("m2", "k2", 1, 90, "o2")],
                     "Catalog_КлючиАналитикиУчетаНоменклатуры": [{"Ref_Key": "k1", "Номенклатура_Key": "i1"}]})
    sold = source.sales(D, D)
    assert (sold["m1"].qty, sold["m1"].total, sold["m1"].orders) == (2, Decimal("350.5"), {"o1"}) and sold["m2"].qty == 1
    only = source.sales(D, D, {"i1": "A55"})
    assert set(only) == {"m1"} and only["m1"].qty == 1
    assert sum(REGISTER in url for url in source.session.urls) == 1  # второй раз из памяти


def test_long_period_is_covered_once():
    source = onec(**{REGISTER: []})
    source.sales(date(2026, 12, 1), D)
    asked = sorted((url.split("ge datetime'")[1][:10], url.split("le datetime'")[1][:10]) for url in source.session.urls)
    assert asked == [("2026-12-01", "2026-12-07"), ("2026-12-08", "2026-12-14"), ("2026-12-15", "2026-12-21"), ("2026-12-22", "2026-12-25")]


def test_client_search():
    assert _spellings("Каримова")[:2] == ["карим" + "ов", "karimov"] and "шахзод" in _spellings("Shahzodning")
    assert "qodirov" in _spellings("Қодиров") and "o'ktam" in _spellings("O‘ktam")
    source = onec(**{"Catalog_Контрагенты": [{"Ref_Key": str(n), "Description": "x"} for n in range(6)]})
    with pytest.raises(TooMany):
        source.client_orders(["Каримов"])
    with pytest.raises(TooMany):
        source.client_orders(["а"])
    source.session.tables = {}
    source.client_orders(["О'Нил')"])
    assert "нил') or" not in source.session.urls[-1].replace("''", "")
