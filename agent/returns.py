"""Возврат и отмена: что именно просят и какой документ для этого нужен. 1С здесь НЕ меняется.

Изучено 27.12.2026 на 155 настоящих возвратах (октябрь-декабрь) и на 191 заказе, о котором писали в чатах:
- возврат это копия реализации: те же клиент, склад, товары, цены, IMEI и маркировки. Своё только дата и кто оформил;
- минус в продажах ложится на того, кто стоит в возврате «Менеджером», а не на того, кто продал;
- после возврата склад принимает товар: «Приходный ордер на товары» был у 110 возвратов из 111;
- график рассрочки и распределение BNPL возврат закрывает сам, отдельно их не трогают;
- «Доставка» в возврат не попадала ни разу. Не уехала: её убирают из заказа и из реализации. Уехала: возвращают
  только товар, а деньги за доставку закрывают приходным ордером;
- возвращают часть: те же строки с нужным количеством и только возвращённые IMEI;
- нет реализации: возврат не нужен, у заказа отменяют проведение;
- ошиблись с оплатой: у платежа отменяют проведение. Клиент заплатил лишнее: операция «Возврат оплаты клиенту».
"""
from __future__ import annotations

import re
import uuid
from collections import Counter
from datetime import datetime

from .onec import EMPTY_REF, ORDERS
from .onec_staff import RETURNS, SHIPMENTS

_CALL_OFF = r"(?:otmen|atmen|[ou]chir|udalit|yo[kg] ?k(?:il|i|u)?b)"
_DELIVERY = re.compile(rf"\bd[ao]sta[vf]k\w*(?: \w+){{0,3}} (?:{_CALL_OFF}|olib|op t|chikar|vo[sz]?z?vr)")
_BACK_MONEY = re.compile(r"\bko?u?p\b.{0,30}(?:yech|echvo|tolan|pul|sum)|\bort[iy]k?cha.{0,20}(?:\d|pul|sum|yech|tol)|marta yech|"
                         r"(?:\bpul|tolov|\bsum+a)\w*.{0,60}\bkaytar|\badash\w*.{0,20}(?:\bpul|tolov)\w*.{0,60}\bkaytar")
_MONEY_OFF = re.compile(rf"(?:tolov|oplat|\bpul|\bsum+a|\bkarta)\w*.{{0,60}}{_CALL_OFF}|{_CALL_OFF}.{{0,30}}\btolov")
_GOODS = re.compile(r"\bvoz?v?rat|\bvazvrat|\bvz\b")
NOT_GONE = re.compile(r"\bchikmagan|\bketmagan|\bchikib ketma")  # «доставкага чикмаган»
HERE = re.compile(r"\btovar\w*(?: \w+){0,3} (?:sklad|dokon|dukon|dokan|magaz|biz[ad]|bzada|kaytgan|keldi|kelgan)|\bsklad\w* (?:kayt|kel)|\bkaytib kel|\bpriyom")


def job(said: str, sums=()) -> str:
    """Какая это из отмен. said: текст после fixes.plain()."""
    text = re.sub(r"\s+", " ", said)
    if _DELIVERY.search(text):
        return "доставка"
    if _BACK_MONEY.search(text) and not re.search(r"\bnarh", text):
        return "деньги"
    if not _GOODS.search(text) and (_MONEY_OFF.search(text) or sums and re.search(_CALL_OFF, text)):
        return "оплата"
    return "товар"


def is_delivery(name: str) -> bool:
    return "доставка" in name.lower()


# ── документ возврата ──
_HEAD = ("Организация_Key", "Партнер_Key", "Контрагент_Key", "Соглашение_Key", "Договор_Key", "Сделка_Key", "Валюта_Key", "Склад_Key",
         "Подразделение_Key", "НалогообложениеНДС", "ЦенаВключаетНДС", "ПорядокРасчетов", "ГруппаФинансовогоУчета_Key", "НаправлениеДеятельности_Key")
_LINE = ("Номенклатура_Key", "Характеристика_Key", "Упаковка_Key", "КоличествоУпаковок", "Количество", "Цена", "Сумма", "СтавкаНДС",
         "СуммаНДС", "СуммаСНДС", "СтатусУказанияСерий", "Серия_Key", "АналитикаУчетаНоменклатуры_Key", "Назначение_Key", "СтатусМаркировки")
_KIND = ("ВидЗапасов_Key", "НомерГТД_Key", "Количество", "СуммаСНДС", "СтавкаНДС", "СуммаНДС", "Серия_Key", "АналитикаУчетаНоменклатуры_Key")
# «В рублях» по-типовому это сумы. В возврате оплата всегда в той же валюте, что и расчёты
_PAY_WAY = {"РасчетыВРубляхОплатаВВалюте": "РасчетыВРубляхОплатаВРублях", "РасчетыВВалютеОплатаВРублях": "РасчетыВВалютеОплатаВВалюте"}


def _take(row: dict, names) -> dict:
    return {name: row[name] for name in names if name in row}


def _numbered(rows: list[dict]) -> list[dict]:
    return [{"LineNumber": str(n), **row} for n, row in enumerate(rows, 1)]


def _split(sale: dict, total: float, debt: float | None) -> list[dict]:
    """Сначала гасится долг по заказу. Что клиент уже оплатил, пишется без заказа: эти деньги остаются за ним."""
    here = total if debt is None else round(min(max(debt, 0), total), 2)
    order = {"Заказ": sale["ЗаказКлиента"], "Заказ_Type": f"StandardODATA.{ORDERS}"}
    parts = [(order, here), ({"Заказ": "", "Заказ_Type": "StandardODATA.Undefined"}, round(total - here, 2))]
    return [{**where, "Сумма": part, "ВалютаВзаиморасчетов_Key": sale["Валюта_Key"], "СуммаВзаиморасчетов": part} for where, part in parts if part]


def pick(sale: dict, imeis=(), items: dict[str, float] | None = None) -> dict[str, float]:
    """Какую часть возвращают: {ключ строки: сколько}. По IMEI или по товарам {ссылка: сколько}. Чего в реализации нет: ValueError."""
    chosen: Counter = Counter()
    by_line = {(line["Номенклатура_Key"], line["Серия_Key"]): line for line in sale["Товары"]}
    known = {row["Имей"]: (row["Номенклатура_Key"], row["Серия_Key"]) for row in sale.get("ИмейКоды", [])}
    for imei in imeis:
        if known.get(imei) not in by_line:
            raise ValueError(f"IMEI {imei} в этой реализации нет")
        chosen[by_line[known[imei]]["АналитикаУчетаНоменклатуры_Key"]] += 1
    for item, count in (items or {}).items():
        lines = [line for line in sale["Товары"] if line["Номенклатура_Key"] == item]
        if len(lines) != 1 or lines[0]["Количество"] < count:
            raise ValueError("товар в реализации не один такой или его меньше, назовите IMEI")
        if any(row["Номенклатура_Key"] == item for row in sale.get("ИмейКоды", [])) and count < lines[0]["Количество"]:
            raise ValueError("возвращают не все штуки, назовите их IMEI")
        chosen[lines[0]["АналитикаУчетаНоменклатуры_Key"]] += count
    return dict(chosen)


def _part(rows: list[dict], part: dict[str, float] | None, packs: str = "") -> list[dict]:
    """Строки с нужным количеством и пересчитанной суммой. None: всё как в реализации."""
    if part is None:
        return rows
    left, out = dict(part), []
    for row in rows:
        count = min(left.get(row["АналитикаУчетаНоменклатуры_Key"], 0), row["Количество"])
        if count > 0:
            left[row["АналитикаУчетаНоменклатуры_Key"]] -= count
            sums = {name: round(row[name] * count / row["Количество"], 2) for name in ("Сумма", "СуммаСНДС", "СуммаНДС") if name in row}
            out.append({**row, **sums, "Количество": count, **({packs: count} if packs else {})})
    return out


def body(sale: dict, maker: str, now: datetime, skip=frozenset(), debt: float | None = None, part: dict[str, float] | None = None, imeis=()) -> dict:
    """Возврат реализации, всей или части (part из pick, imeis: какие штуки). maker: на кого ляжет минус в продажах. skip: ссылки товаров, которые не возвращают (доставка).
    debt: сколько клиент ещё должен по заказу; None: весь."""
    link = {"ДокументРеализации": sale["Ref_Key"], "ДокументРеализации_Type": f"StandardODATA.{SHIPMENTS}"}
    own = {**link, "СпособОпределенияСебестоимости": "ИзДокументаПродажи"}
    goods = _part([line for line in sale["Товары"] if line["Номенклатура_Key"] not in skip], part, "КоличествоУпаковок")
    keys = {line["АналитикаУчетаНоменклатуры_Key"] for line in goods}
    kinds = _part([row for row in sale["ВидыЗапасов"] if row["АналитикаУчетаНоменклатуры_Key"] in keys], part)
    series = {(line["Номенклатура_Key"], line["Серия_Key"]) for line in goods}
    units = [row for row in sale.get("ИмейКоды", []) if row["Имей"] in imeis or not imeis and (row["Номенклатура_Key"], row["Серия_Key"]) in series]
    marks = [row for row in sale.get("Маркировки", []) if (row["Номенклатура_Key"], row["Серия_Key"]) in series]
    total = round(sum(line["СуммаСНДС"] for line in goods), 2)
    return {
        "Date": f"{now:%Y-%m-%dT%H:%M:%S}", **_take(sale, _HEAD), **link,
        "ХозяйственнаяОперация": "ВозвратТоваровОтКлиента", "СпособКомпенсации": "ВернутьДенежныеСредства",
        "ВариантПриемкиТоваров": "РазделенаТолькоПоНакладным", "Менеджер_Key": maker, "СуммаДокумента": total,
        "ПорядокОплаты": _PAY_WAY.get(sale["ПорядокОплаты"], sale["ПорядокОплаты"]),
        "Товары": _numbered([{**_take(line, _LINE), "КодСтроки": "0", **own} for line in goods]),
        "ВидыЗапасов": _numbered([{**_take(row, _KIND), "ВидЗапасовОтгрузки_Key": row["ВидЗапасов_Key"],
                                   "АналитикаУчетаНоменклатурыОтгрузки_Key": row["АналитикаУчетаНоменклатуры_Key"],
                                   "ИдентификаторСтроки": str(uuid.uuid4()), **own} for row in kinds]),
        "ИмейКоды": _numbered([_take(row, ("Номенклатура_Key", "Имей", "Серия_Key")) for row in units]),
        "Маркировки": _numbered([_take(row, ("Номенклатура_Key", "Маркировка", "Серия_Key", "Ключ")) for row in marks]),
        "РасшифровкаПлатежа": _numbered(_split(sale, total, debt))}


def receipt(back: dict, maker: str, now: datetime) -> dict:
    """Приходный ордер по возврату: товар принят на склад. back: возврат, как его отдала 1С."""
    imeis, marks = ({row["Номенклатура_Key"] for row in back.get(table, [])} for table in ("ИмейКоды", "Маркировки"))
    return {
        "Date": f"{now:%Y-%m-%dT%H:%M:%S}", "Склад_Key": back["Склад_Key"], "Распоряжение": back["Ref_Key"],
        "Распоряжение_Type": f"StandardODATA.{RETURNS}", "Ответственный_Key": maker, "Статус": "Принят",
        "СкладскаяОперация": "ПриемкаПоВозвратуОтКлиента", "ХозяйственнаяОперация": "ВозвратТоваровОтКлиента",
        "Отправитель": back["Партнер_Key"], "Отправитель_Type": "StandardODATA.Catalog_Партнеры",
        "Товары": _numbered([{**_take(line, ("Номенклатура_Key", "Характеристика_Key", "Назначение_Key", "Упаковка_Key", "КоличествоУпаковок",
                                             "Количество", "СтатусУказанияСерий", "Серия_Key")),
                              "СтатусИмей": "*" if line["Номенклатура_Key"] in imeis else "",
                              "СтатусМаркировки": "*" if line["Номенклатура_Key"] in marks else ""} for line in back["Товары"]]),
        "ИмейКоды": _numbered([_take(row, ("Номенклатура_Key", "Имей", "Серия_Key")) for row in back.get("ИмейКоды", [])]),
        "Маркировки": _numbered([_take(row, ("Номенклатура_Key", "Маркировка", "Серия_Key", "Ключ")) for row in back.get("Маркировки", [])])}


# ── убрать доставку из заказа и реализации ──
def clean(row: dict) -> dict:
    return {name: value for name, value in row.items() if "navigationLinkUrl" not in name}


def _shorter(stages: list[dict], fee: float, names=("СуммаПлатежа",)) -> list[dict]:
    """График без доставки. Доставка бывает целиком в первом платеже, бывает размазана по всем."""
    rows = [clean(row) for row in stages]
    sums = [row["СуммаПлатежа"] for row in rows]
    count, goods = len(sums), round(sum(sums) - fee, 2)
    each = round(goods / count / 1000) * 1000  # так делит сама 1С: поровну до тысяч, остаток в последнем платеже
    even = [each] * (count - 1) + [round(goods - each * (count - 1), 2)]
    if count > 2 and each > 0 and all(-1 <= total - left <= fee + 1 for total, left in zip(sums[:-1], even)) and abs(sums[-1] - even[-1]) <= max(fee, 500 * count):
        return [{**row, **{name: left for name in names}} for row, left in zip(rows, even)]
    first = len(sums) > 1 and abs(sums[0] - sums[1] - fee) < fee / 2
    if not first and max(sums) - min(sums) > 0.02 * max(sums):
        raise ValueError("график с отдельным первым взносом, его пересчитает человек")
    cut = [fee] + [0] * (len(sums) - 1) if first or len(sums) == 1 else [fee // len(sums)] * len(sums)
    cut[-1] += fee - sum(cut)
    if any(total < less for total, less in zip(sums, cut)):
        raise ValueError("платёж в графике меньше доставки")
    return [{**row, **{name: round(total - less, 2) for name in names}} for row, total, less in zip(rows, sums, cut)]


def no_delivery(order: dict, sale: dict, rides) -> tuple[dict, dict]:
    """Что записать в заказ и в реализацию, чтобы доставки в них не было. В заказе строку отменяют, в реализации убирают."""
    lines = [line for line in sale["Товары"] if line["Номенклатура_Key"] in rides]
    fee = round(sum(line["СуммаСНДС"] for line in lines), 2)
    asked = round(sum(line["СуммаСНДС"] for line in order["Товары"] if line["Номенклатура_Key"] in rides and not line["Отменено"]), 2)
    if not fee or fee != asked:
        raise ValueError(f"доставка в заказе {asked:g}, в реализации {fee:g}")
    gone, total = {line["КлючСвязи"] for line in lines}, round(sale["СуммаДокумента"] - fee, 2)
    if total <= 0 or total != round(order["СуммаДокумента"] - fee, 2):
        raise ValueError("суммы заказа и реализации разные")
    return ({"Товары": [{**clean(line), "Отменено": True} if line["Номенклатура_Key"] in rides else clean(line) for line in order["Товары"]],
             "ЭтапыГрафикаОплаты": _shorter(order["ЭтапыГрафикаОплаты"], fee), "СуммаДокумента": total},
            {"Товары": _numbered([{k: v for k, v in clean(line).items() if k != "LineNumber"} for line in sale["Товары"] if line["Номенклатура_Key"] not in rides]),
             "СкидкиНаценки": _numbered([{k: v for k, v in clean(row).items() if k != "LineNumber"} for row in sale.get("СкидкиНаценки", []) if row["КлючСвязи"] not in gone]),
             "ЭтапыГрафикаОплаты": _shorter(sale["ЭтапыГрафикаОплаты"], fee, ("СуммаПлатежа", "СуммаВзаиморасчетов")),
             "СуммаДокумента": total, "СуммаВзаиморасчетов": total})


def _plain(value) -> str:
    return f"{float(value):g}" if isinstance(value, (int, float)) and not isinstance(value, bool) and abs(value) < 1e5 else \
        f"{float(value):.2f}" if isinstance(value, (int, float)) and not isinstance(value, bool) else str(value)


_ORDERLESS = ("LineNumber", "ИдентификаторСтроки", "Ключ")  # порядок строк в 1С бывает другим, это не ошибка


def unlike(made: dict, real: dict, but=()) -> list[str]:
    """Чем документ в 1С отличается от того, что собрали. Пусто: всё совпало."""
    wrong = []
    for name, value in made.items():
        if name in ("Date", *but):
            continue
        if not isinstance(value, list):
            if (real.get(name) or EMPTY_REF) != (value or EMPTY_REF):
                wrong.append(name)
            continue
        if name == "РасшифровкаПлатежа":  # одну сумму 1С иногда пишет несколькими строками
            sums = [Counter(), Counter()]
            for found, rows in zip(sums, (value, real.get(name) or []) if value else ()):
                for row in rows:
                    found[tuple(str(row.get(f)) for f in ("Заказ", "ОснованиеПлатежа") if f in value[0])] += round(float(row["Сумма"]) * 100)
            wrong += [name] if sums[0] != sums[1] or not value and real.get(name) else []
            continue
        fields = [f for f in (value[0] if value else ()) if f not in _ORDERLESS]
        mine, theirs = (sorted(tuple(_plain(row.get(f)) for f in fields) for row in rows) for rows in (value, real.get(name) or []))
        if len(mine) != len(theirs):
            wrong.append(f"{name}: строк {len(theirs)} вместо {len(mine)}")
        elif mine != theirs:
            wrong += sorted({f"{name}.{f}" for a, b in zip(mine, theirs) for f, x, y in zip(fields, a, b) if x != y})
    return wrong
