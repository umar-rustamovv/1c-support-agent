"""Чтение 1С через OData по одному заказу или клиенту. Только GET: меняет базу один doing.py.

Правила расчёта взяты из 1c-telegram-bot (bot/odata.py): остаток = движения регистра «РасчетыСКлиентами»,
оплачено = сумма заказа − остаток, график = табличная часть «ЭтапыГрафикаОплаты».
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from urllib.parse import quote

import requests

EMPTY_REF = "00000000-0000-0000-0000-000000000000"
ORDERS = "Document_ЗаказКлиента"
SETTLEMENTS = "AccumulationRegister_РасчетыСКлиентами_RecordType"
PAYMENTS = "AccumulationRegister_ДвиженияДенежныеСредстваКонтрагент_RecordType"
PAYMENT_OPERATIONS = ("ПоступлениеОплатыОтКлиента", "ПоступлениеОплатыОтКлиентаПоПлатежнойКарте")
ORDER_FIELDS = "Ref_Key,Number,Date,СуммаДокумента,Валюта_Key,Контрагент_Key,ЭтапыГрафикаОплаты"


class OneCError(Exception):
    pass


@dataclass(frozen=True)
class Order:
    ref: str
    number: str
    date: date
    total: Decimal
    currency: str
    client_key: str
    stages: tuple[tuple[date, Decimal], ...] = ()


@dataclass(frozen=True)
class Payment:
    date: date
    amount: Decimal
    currency: str


@dataclass(frozen=True)
class Debt:
    paid: Decimal
    remaining: Decimal
    overdue: Decimal = Decimal(0)
    overdue_days: int = 0
    next_date: date | None = None
    next_amount: Decimal = Decimal(0)


def phone_key(raw: str) -> str:
    """Последние 9 цифр: +998 90 123-45-67 и 901234567 это один номер."""
    digits = re.sub(r"\D", "", raw or "")
    return digits[-9:] if len(digits) >= 9 else ""


def count_debt(order: Order, remaining: Decimal, today: date) -> Debt:
    paid = order.total - remaining
    due, next_date, next_amount, first_unpaid = Decimal(0), None, Decimal(0), None
    running = Decimal(0)
    for day, amount in sorted(order.stages):
        running += amount
        unpaid = min(amount, running - paid)
        if unpaid <= 0:
            continue
        if day < today:
            due += unpaid
            first_unpaid = first_unpaid or day
        elif next_date is None:
            next_date, next_amount = day, unpaid
        elif day == next_date:
            next_amount += unpaid
    return Debt(paid, remaining, due, (today - first_unpaid).days if first_unpaid else 0, next_date, next_amount)


def _amount(value) -> Decimal:
    return Decimal(str(value or 0))


def _day(value: str) -> date:
    return datetime.fromisoformat(str(value)[:19]).date()


def _literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


class OneC:
    def __init__(self, url: str, user: str, password: str, timeout: float = 40) -> None:
        if not (url and user):
            raise OneCError("Не заполнены ONEC_ODATA_URL и ONEC_ODATA_USER в .env")
        if not url.lower().startswith("https://"):
            raise OneCError("ONEC_ODATA_URL должен начинаться с https://")
        self.base = url.rstrip("/") + "/"
        self.session = requests.Session()
        self.session.auth = (user.encode("utf-8"), password.encode("utf-8"))  # 1С ждёт UTF-8
        self.timeout = timeout
        self._currencies: dict[str, str] = {}

    def get(self, entity: str, **params) -> list[dict]:
        query = {"$format": "json", **{f"${k}": v for k, v in params.items() if v is not None}}
        # Пробел уходит как %20: «+» 1С читает буквально и фильтр падает.
        tail = "&".join(f"{k}={quote(str(v), safe=chr(39) + '(),:-')}" for k, v in query.items())
        url = self.base + quote(entity, safe="/(),='$:") + "?" + tail
        for attempt in range(2):
            try:
                response = self.session.get(url, timeout=self.timeout)
                if response.status_code not in (502, 503, 504):
                    break
                error = f"HTTP {response.status_code}"
            except requests.RequestException as problem:
                error = type(problem).__name__
            if attempt:
                raise OneCError(f"нет связи с 1С ({error})")
            time.sleep(2)
        if response.status_code in (401, 403):
            raise OneCError(f"1С не дала прочитать {entity}: неверный пароль или нет прав ({response.status_code})")
        if not response.ok:
            raise OneCError(f"1С ответила {response.status_code} на {entity}")
        response.encoding = "utf-8"
        return response.json().get("value", [])

    def _currency(self, key: str) -> str:
        if not key or key == EMPTY_REF:
            return ""
        if key not in self._currencies:
            # Отбор по ссылке часть справочников этой базы не принимает, поэтому валюты читаем списком.
            rows = self.get("Catalog_Валюты", select="Ref_Key,Description")
            self._currencies = {row["Ref_Key"]: str(row.get("Description") or "").strip() for row in rows}
        return self._currencies.get(key, "")

    def _order(self, row: dict) -> Order:
        stages = tuple(
            (_day(stage["ДатаПлатежа"]), _amount(stage.get("СуммаПлатежа")))
            for stage in row.get("ЭтапыГрафикаОплаты") or []
            if stage.get("СуммаПлатежа") and str(stage.get("ДатаПлатежа") or "0001") > "0002"
        )
        return Order(row["Ref_Key"], str(row["Number"]).strip(), _day(row["Date"]), _amount(row["СуммаДокумента"]),
                     self._currency(row.get("Валюта_Key", "")), row.get("Контрагент_Key") or EMPTY_REF, stages)

    def order(self, number: str) -> Order | None:
        rows = self.get(ORDERS, select=ORDER_FIELDS, top=2,
                        filter=f"Number eq {_literal(number)} and Posted eq true and DeletionMark eq false")
        # Номера могут повториться в другом году или организации: гадать, чей это заказ, нельзя.
        return self._order(rows[0]) if len(rows) == 1 else None

    def orders_of(self, client_key: str, limit: int = 15) -> list[Order]:
        if client_key == EMPTY_REF:
            return []
        rows = self.get(ORDERS, select=ORDER_FIELDS, top=limit, orderby="Date desc",
                        filter=f"Контрагент_Key eq guid'{client_key}' and Posted eq true and DeletionMark eq false")
        return [self._order(row) for row in rows]

    def debt(self, order: Order, today: date) -> Debt | None:
        """None: по заказу нет движений расчётов, говорить клиенту «долга нет» нельзя."""
        rows = self.get(SETTLEMENTS, select="RecordType,Active,Сумма",
                        filter=f"ЗаказКлиента eq cast(guid'{order.ref}', '{ORDERS}')")
        rows = [row for row in rows if row.get("Active", True)]
        if not rows:
            return None
        remaining = sum((_amount(r.get("Сумма")) * (-1 if r.get("RecordType") == "Expense" else 1) for r in rows),
                        Decimal(0))
        return count_debt(order, remaining, today)

    def payments(self, order: Order) -> list[Payment]:
        kinds = " or ".join(f"ХозяйственнаяОперация eq '{name}'" for name in PAYMENT_OPERATIONS)
        rows = self.get(PAYMENTS, select="Period,Active,СуммаОплатыВВалютеПлатежа,ВалютаПлатежа_Key",
                        filter=f"ОбъектРасчетов eq cast(guid'{order.ref}', '{ORDERS}') and ({kinds})")
        found = [Payment(_day(r["Period"]), _amount(r.get("СуммаОплатыВВалютеПлатежа")),
                         self._currency(r.get("ВалютаПлатежа_Key", "")))
                 for r in rows if r.get("Active", True) and _amount(r.get("СуммаОплатыВВалютеПлатежа"))]
        return sorted(found, key=lambda p: p.date)

    def phones(self, client_key: str) -> set[str]:
        """Телефоны контрагента и его партнёра, последние 9 цифр."""
        if client_key == EMPTY_REF:
            return set()
        found: set[str] = set()
        rows = self.get("Catalog_Контрагенты", select="Ref_Key,Партнер_Key,КонтактнаяИнформация",
                        filter=f"Ref_Key eq guid'{client_key}'")
        partner = rows[0].get("Партнер_Key") if rows else None
        if partner and partner != EMPTY_REF:
            rows += self.get("Catalog_Партнеры", select="Ref_Key,КонтактнаяИнформация",
                             filter=f"Ref_Key eq guid'{partner}'")
        for row in rows:
            for item in row.get("КонтактнаяИнформация") or []:
                if item.get("Тип") == "Телефон":
                    # В одной строке иногда пишут два номера через запятую.
                    for part in re.split(r"[,;/]", str(item.get("Представление") or "")) + [item.get("НомерТелефона")]:
                        found.add(phone_key(part or ""))
        return found - {""}

    def latest_order(self) -> Order | None:
        """Для проверки связи: последний проведённый заказ."""
        rows = self.get(ORDERS, select=ORDER_FIELDS, top=1, orderby="Date desc",
                        filter="Posted eq true and DeletionMark eq false")
        return self._order(rows[0]) if rows else None


class NoOneC:
    """Ключей 1С ещё нет: бот здоровается и отвечает из знаний, вопросы по 1С передаёт человеку."""

    def __getattr__(self, name):
        def missing(*args, **kwargs):
            raise OneCError("1С не подключена, впишите ONEC_ODATA_ в .env")
        return missing


class DemoOneC:
    """Выдуманные данные: попробовать агента без 1С."""

    PHONE = "901234567"

    def __init__(self) -> None:
        d = date
        self._orders = {o.number: o for o in (
            Order("demo-1", "ON-26/00001", d(2026, 9, 5), Decimal(6_000_000), "UZS", "client-1",
                  tuple((d(2026 + (8 + i) // 12, (8 + i) % 12 + 1, 5), Decimal(500_000)) for i in range(12))),
            Order("demo-2", "ON-26/00002", d(2026, 8, 10), Decimal(3_600_000), "UZS", "client-2",
                  tuple((d(2026 + (7 + i) // 12, (7 + i) % 12 + 1, 10), Decimal(600_000)) for i in range(6))),
        )}
        self._paid = {"demo-1": [Payment(d(2026, m, 5), Decimal(500_000), "UZS") for m in (9, 10, 11, 12)],
                      "demo-2": [Payment(d(2026, m, 10), Decimal(600_000), "UZS") for m in (8, 9)]}
        self._phones = {"client-1": {self.PHONE}, "client-2": {"935555555"}}

    def order(self, number):
        return self._orders.get(number)

    def orders_of(self, client_key, limit=15):
        return [o for o in self._orders.values() if o.client_key == client_key]

    def debt(self, order, today):
        return count_debt(order, order.total - sum(p.amount for p in self._paid[order.ref]), today)

    def payments(self, order):
        return self._paid[order.ref]

    def phones(self, client_key):
        return self._phones.get(client_key, set())
