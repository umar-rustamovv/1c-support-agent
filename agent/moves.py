"""Перенос денег с заказа на заказ. 1С здесь НЕ меняется.

Изучено 27.12.2026 на 17 670 платежах с октября: деньги переносят, меняя заказ в самом платеже. Номер, дата и сумма платежа остаются.
Заказ в строке, основание и клиент платежа всегда одни и те же, поэтому меняются вместе. В кассовом ордере ещё и текст основания.
"""
from __future__ import annotations

import re
import uuid

from .onec import ORDERS
from .returns import clean

_NUMBER = re.compile(r"[A-Z]{2}-\d\d/\d{5}", re.I)
_SUM = r"(?:pulini|puli|pulni|sum+a\w*ni|tolovini|tolovni)\b"
_POINT = re.compile(rf"(?:shu|bu)(?:ni\w*)? (?:\w+ )?{_SUM}|(?:shu |bu )?\w+dagi\b(?! \w+ga\b)|(?:shu |bu )?(?!(?:kay|yangi)\w*dan)\w+dan\b")  # сразу после номера: «шуни пулини», «договордаги»
_MONEY = re.compile(rf"\b{_SUM}|\b(?:shundan|bundan)\b|kop ?ro|\bkop\b|ortikcha|\d ?(?:som\w*|ming?|min)? ?ni\b|"
                    r"\w*ga\b.{0,25}(?:tolavor|tolagan|tolab ko|tashavor|tashlavor|tushib|tushgan|oplata bo)")
_DEAD = re.compile(r".{0,25}(?:vo[sz]?z?vrat|\bvz\b|[oa]tmen)")
_NEED = re.compile(r"\b(?:tashlash\w*|tashiman|tolash\w*|tushish\w*) ?ker|\btashiman\b")
_THERE = re.compile(r"\b(?:shunga|unga|bunga|\w{4,}ga)\b.{0,40}\b[ou]tk[aio]|\by[ae]n?gi|\bikkinchi|\bnoviy|\bkaytadan|\byangidan")
_BEFORE = re.compile(r"\b(?:dog|shartnoma|zakaz)\w*dan$")  # «шу договордан НОМЕР»


def way(raw: str, plain) -> tuple[str, str] | None:
    """(откуда, куда) по словам возле номеров. None: по словам не понять. plain: fixes.plain."""
    found = list(_NUMBER.finditer(raw))
    numbers = list(dict.fromkeys(m[0].upper() for m in found))
    if len(numbers) != 2:
        return None
    flat = lambda text: re.sub(r"\s+", " ", plain(text)).strip(" ,.:;")
    score = dict.fromkeys(numbers, 0)  # больше: деньги отсюда
    for n, m in enumerate(found):
        after = flat(raw[m.end():found[n + 1].start() if n + 1 < len(found) else len(raw)])
        name, money, there = m[0].upper(), _MONEY.search(after), _THERE.search(after)
        if _BEFORE.search(flat(raw[found[n - 1].end() if n else 0:m.start()])):
            score[name] += 6
        if _POINT.match(after):
            score[name] += 4
        elif _NEED.search(after):
            score[name] -= 3
        elif money and (not there or money.start() <= there.start()):
            score[name] += 1
        elif there or re.match(r"(?:shu |bu )?\w*ga\b", after):
            score[name] -= 2
        if _DEAD.match(after):
            score[name] += 3
    first, second = numbers
    if score[first] == score[second]:
        return None
    return (first, second) if score[first] > score[second] else (second, first)


def basis(order: dict) -> str:
    """Как пишет сама 1С: «Заказ клиента ON-26/00001 от 10.12.2026 9:36:53», полночь без времени."""
    day, _, clock = str(order["Date"]).partition("T")
    when = "" if clock in ("", "00:00:00") else f" {int(clock[:2])}{clock[2:]}"
    return f"Заказ клиента {str(order['Number']).strip()} от {day[8:10]}.{day[5:7]}.{day[:4]}{when}"


def moved(paper: dict, old: str, order: dict, amount: float | None = None) -> dict:
    """Что записать в платёж, чтобы деньги стояли на другом заказе. old: ссылка прежнего заказа. amount: перенести только часть."""
    rows = [clean(row) for row in paper["РасшифровкаПлатежа"]]
    if len(rows) != 1 or rows[0]["Заказ"] != old:
        raise ValueError("платёж разнесён на несколько заказов")
    row, link = rows[0], f"StandardODATA.{ORDERS}"
    if row["ВалютаВзаиморасчетов_Key"] != order["Валюта_Key"]:
        raise ValueError("валюты платежа и заказа разные")
    there = {**row, "Заказ": order["Ref_Key"], "Заказ_Type": link, "ОснованиеПлатежа": order["Ref_Key"], "ОснованиеПлатежа_Type": link,
             "Партнер_Key": order["Партнер_Key"]}
    if amount is not None and amount != row["Сумма"]:
        if not 0 < amount < row["Сумма"] or row["Сумма"] != row["СуммаВзаиморасчетов"] or row.get("СуммаНДС"):
            raise ValueError("эту сумму от платежа не отделить")
        if paper["Контрагент_Key"] != order["Контрагент_Key"]:
            raise ValueError("клиенты разные, один платёж на двоих не поделить")
        rest = round(row["Сумма"] - amount, 2)
        parts = [{**row, "Сумма": rest, "СуммаВзаиморасчетов": rest}, {**there, "LineNumber": "2", "Сумма": amount, "СуммаВзаиморасчетов": amount}]
        if "ИдентификаторСтроки" in row:
            parts[1]["ИдентификаторСтроки"] = str(uuid.uuid4())
        return {"РасшифровкаПлатежа": parts}
    change = {"РасшифровкаПлатежа": [there], "Партнер_Key": order["Партнер_Key"], "Контрагент_Key": order["Контрагент_Key"]}
    if paper.get("ДокументОснование"):
        change |= {"ДокументОснование": order["Ref_Key"], "ДокументОснование_Type": link, "Основание": basis(order)}
    return change
