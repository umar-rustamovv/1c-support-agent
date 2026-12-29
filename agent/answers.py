"""Ответы по 1С. Чей это чат и какие у человека права, решает программа, а не текст сообщения."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from .names import Names
from .onec import Debt, Order
from .onec_staff import Doc, Sold, TooMany
from .staff import Person
from .store import Store
from .texts import say
from .understand import Asked
from .words import tokens

CONFIRM_TRIES = 3  # попыток подтвердить заказ в сутки на чат
MAX_DAYS = 92
RIGHT = {"продажи": "продажи", "заказ": "заказы", "заказы клиента": "заказы", "долг": "заказы", "оплаты": "заказы",
         "склад": "склад", "закупки": "закупки", "курс": None}
TOPIC = {"заказ": "заказы", "заказы клиента": "заказы", "оплаты": "платежи", "курс": "общее"}


class NeedHuman(Exception):
    """Бот сам не ответит: причина для человека из поддержки."""


def quantity(value) -> str:
    return f"{value.normalize():f}" if isinstance(value, Decimal) else str(value)


def money(value, currency: str = "") -> str:
    text = f"{value:,.2f}".replace(",", " ").replace(".", ",").removesuffix(",00")
    return f"{text} {currency}".strip()


def day(value: date) -> str:
    return f"{value:%d.%m.%Y}"


class Answers:
    """Ответы для одного чата."""

    def __init__(self, onec, names: Names, store: Store, chat_id: int, person: Person | None, lang: str, today: date) -> None:
        self.onec, self.names, self.store, self.chat_id = onec, names, store, chat_id
        self.person, self.lang, self.today = person, lang, today

    def say(self, key: str, **values) -> str:
        return say(self.lang, key, **values)

    def answer(self, asked: Asked) -> str:
        if self.person is None:
            return self._client(asked)
        need = RIGHT[asked.kind]
        if need and need not in self.person.rights:
            return self.say("no_right", right=need)
        make = {"продажи": self._sales, "заказ": self._card, "заказы клиента": self._client_orders, "долг": self._debt,
                "оплаты": self._pays, "склад": self._stock, "закупки": self._purchases, "курс": self._rate}[asked.kind]
        try:
            return make(asked)
        except TooMany:
            return self.say("need_more")

    # ── клиент: только свой заказ и только после проверки телефона ──
    def _client(self, asked: Asked) -> str:
        if asked.kind not in ("заказ", "долг", "оплаты"):
            raise NeedHuman("вопрос по данным 1С от человека не из списка сотрудников")
        if not asked.orders:
            return self.say("need_order")
        chat = self.store.chat(self.chat_id)
        if not chat["phone"]:
            return self.say("need_contact")
        number = asked.orders[0]
        order = self.onec.order(number)
        if not chat["client_key"] or order is None or order.client_key != chat["client_key"]:
            if self.store.count("confirm", 86400, self.chat_id) >= CONFIRM_TRIES:
                raise NeedHuman("три раза за сутки не подтвердился заказ")
            self.store.add_event(self.chat_id, "confirm")
            # Нет такого заказа или он чужой: ответ один, иначе по нему можно подбирать номера.
            if order is None or chat["phone"] not in self.onec.phones(order.client_key):
                return self.say("not_yours", order=number)
            self.store.update_chat(self.chat_id, client_key=order.client_key)
        return self._pays_text(order) if asked.kind == "оплаты" else self._debt_text(order)

    # ── заказы ──
    def _orders(self, asked: Asked, make) -> str:
        parts = []
        for number in asked.orders[:5]:
            order = self.onec.order(number)
            parts.append(make(order) if order else self.say("no_order", order=number))
        return "\n\n".join(parts)

    def _docs(self, title: str, docs: list[Doc] | None, currency: str) -> str:
        if docs is None:
            return f"{self.say(title)}: {self.say('unread')}"
        lines = [self.say("doc", number=d.number, date=day(d.date), total=money(d.total, currency),
                          posted=self.say("posted" if d.posted else "not_posted")) for d in docs]
        return f"{self.say(title)}: {'; '.join(lines) or self.say('no')}"

    def _card(self, asked: Asked) -> str:
        if not asked.orders:
            return self._client_orders(asked) if asked.rest or asked.sellers else self.say("need_order")
        return "\n\n".join(self._one_card(number) for number in asked.orders[:3])

    def _one_card(self, number: str) -> str:
        card = self.onec.card(number)
        if card is None:
            return self.say("no_order", order=number)
        order, none = card.order, self.say("none")
        seller = self.say("unread") if card.sellers is None else ", ".join(card.sellers) or none
        lines = [self.say("card", order=order.number, date=day(order.date), client=card.client or none, seller=seller,
                          posted=self.say("posted" if card.posted else "not_posted"), agreement=card.agreement or none,
                          store=card.warehouse or none, total=money(order.total, order.currency))]
        lines += [self.say("goods", name=x.name, qty=quantity(x.qty)) for x in card.lines[:10]]
        if len(card.lines) > 10:
            lines.append(self.say("goods_more", n=len(card.lines) - 10))
        return "\n".join(lines + [self._docs(title, getattr(card, title), order.currency)
                                  for title in ("shipments", "returns", "acquiring")])

    def _people(self, asked: Asked) -> list[str]:
        """Имя клиента: незнакомые слова. Если имя совпало с продавцом, берём и его."""
        return list(asked.rest) or [word for name in list(asked.sellers.values())[:1] for word in tokens(name)[:1]]

    def _client_orders(self, asked: Asked) -> str:
        words = self._people(asked)
        if not words:
            return self.say("need_client")
        found = self.onec.client_orders(words)
        if not found:
            return self.say("no_client", name=" ".join(words))
        return "\n\n".join("\n".join([f"{name}:"] + (
            [self.say("client_order", order=o.number, date=day(o.date), total=money(o.total, o.currency)) for o in orders]
            or [self.say("no_orders")])) for name, orders in found.items())

    def _debt(self, asked: Asked) -> str:
        if asked.orders:
            return self._orders(asked, self._debt_text)
        words = self._people(asked)
        if not words:
            return self.say("need_order")
        found = self.onec.client_orders(words)
        if not found:
            return self.say("no_client", name=" ".join(words))
        return "\n\n".join("\n".join([f"{name}:"] + ([self._short_debt(o) for o in orders] or [self.say("no_orders")]))
                           for name, orders in found.items())

    def _short_debt(self, order: Order) -> str:
        debt = self.onec.debt(order, self.today)
        if debt is None:
            return self.say("no_debt_data", order=order.number, date=day(order.date))
        late = self.say("late", sum=money(debt.overdue, order.currency)) if debt.overdue else ""
        return self.say("client_debt", order=order.number, date=day(order.date), left=money(debt.remaining, order.currency), late=late)

    def _debt_text(self, order: Order) -> str:
        debt: Debt | None = self.onec.debt(order, self.today)
        if debt is None:
            raise NeedHuman(f"по заказу {order.number} в 1С ещё нет расчётов")
        if debt.remaining < 0:
            raise NeedHuman(f"по заказу {order.number} в 1С переплата")
        lines = [self.say("debt", order=order.number, total=money(order.total, order.currency),
                          paid=money(debt.paid, order.currency), left=money(debt.remaining, order.currency))]
        if debt.overdue:
            lines.append(self.say("overdue", sum=money(debt.overdue, order.currency), days=debt.overdue_days))
        elif debt.remaining:
            lines.append(self.say("on_time"))
        if debt.next_date:
            lines.append(self.say("next", date=day(debt.next_date), sum=money(debt.next_amount, order.currency)))
        return "\n".join(lines)

    def _pays(self, asked: Asked) -> str:
        return self._orders(asked, self._pays_text) if asked.orders else self.say("need_order")

    def _pays_text(self, order: Order) -> str:
        pays = self.onec.payments(order)
        if not pays:
            return self.say("no_pays", order=order.number)
        head = self.say("pays", order=order.number) + (" " + self.say("last_pays") if len(pays) > 12 else "")
        return "\n".join([head] + [f"{day(p.date)}: {money(p.amount, p.currency)}" for p in pays[-12:]])

    # ── продажи ──
    def _span(self, start: date, end: date) -> str:
        return day(start) if start == end else f"{day(start)}–{day(end)}"

    def _active(self, sellers: dict[str, str]) -> dict[str, str]:
        """Подошло несколько тёзок: оставляем тех, кто сейчас продаёт."""
        if len(sellers) < 2:
            return sellers
        active = self.onec.active_sellers(self.today)
        return {ref: name for ref, name in sellers.items() if ref in active} or sellers

    def _sales(self, asked: Asked) -> str:
        start, end = asked.dates or (self.today, self.today)
        if (end - start).days >= MAX_DAYS:
            return self.say("long_period")
        sellers = self._active(asked.sellers)
        if asked.me and not sellers:
            sellers = self._active(self.names.seller(tokens(self.person.name), fuzzy=False)[0])
            if len(sellers) != 1:  # чужие продажи вместо своих показать нельзя
                return self.say("no_me")
        if asked.rest and not sellers:
            return self.say("no_seller", name=" ".join(asked.rest))
        if len(sellers) > 10:
            return self.say("need_surname")
        items, title = None, ""
        if asked.items:
            items, used = self.names.products(list(asked.items))
            name = " ".join(used or asked.items)
            if not items:
                return self.say("no_item", name=name)
            if len(items) > 200:
                return self.say("need_more")
            title = self.say("item", name=name)
        sold = self.onec.sales(start, end, items)
        lines = [self.say("sales_head", period=self._span(start, end), item=title)]
        if sellers:
            lines += [self._sold(name, sold[ref]) if ref in sold else self.say("sales_zero", name=name)
                      for ref, name in sorted(sellers.items(), key=lambda pair: pair[1])]
            return "\n".join(lines)
        if not sold:
            return f"{lines[0]}: {self.say('sales_none')}"
        known = self.names.sellers()
        table = sorted(sold.items(), key=lambda pair: -pair[1].total)
        lines += [f"{n}. " + self._sold(known.get(ref) or self.say("nobody"), x) for n, (ref, x) in enumerate(table[:15], 1)]
        if len(table) > 15:
            lines.append(self.say("sales_more", n=len(table) - 15))
        lines.append(self.say("sales_all", qty=quantity(sum((x.qty for x in sold.values()), Decimal(0))),
                              total=money(sum((x.total for x in sold.values()), Decimal(0)), "USD")))
        return "\n".join(lines)

    def _sold(self, name: str, sold: Sold) -> str:
        return self.say("sales_line", name=name, qty=quantity(sold.qty), orders=len(sold.orders), total=money(sold.total, "USD"))

    # ── склад, закупки, курс ──
    def _stock(self, asked: Asked) -> str:
        if not asked.items:
            return self.say("no_item", name=" ".join(asked.rest)) if asked.rest else self.say("need_item")
        items, used = self.names.products(list(asked.items))
        name = " ".join(used or asked.items)
        if not items:
            return self.say("no_item", name=name)
        if len(items) > 300:
            return self.say("need_more")
        stock = self.onec.stock(items)
        if not stock:
            return self.say("no_stock", name=name)
        table = sorted(stock.items(), key=lambda pair: (-sum(pair[1].values()), pair[0]))
        lines = [self.say("stock_line", name=title, places=", ".join(
            self.say("place", place=self.say("no_place") if place == "?" else place, qty=quantity(n))
            for place, n in sorted(at.items()))) for title, at in table[:12]]
        if len(table) > 12:
            lines.append(self.say("stock_more", n=len(table) - 12))
        return "\n".join(lines + [self.say("stock_note")])

    def _purchases(self, asked: Asked) -> str:
        words = self._people(asked) or list(asked.items)
        if not words:
            return self.say("need_supplier")
        start, end = asked.dates or (self.today - timedelta(days=44), self.today)
        if (end - start).days >= 366:
            return self.say("long_period")
        found = self.onec.purchases(words, start, end)
        if not found:
            return self.say("no_purchases", name=" ".join(words), period=self._span(start, end))
        lines = []
        for p in found:
            goods = "; ".join(f"{x.name} × {quantity(x.qty)}" for x in p.lines[:6]) or self.say("no")
            goods += " " + self.say("goods_more", n=len(p.lines) - 6) if len(p.lines) > 6 else ""
            lines.append(self.say("purchase", number=p.doc.number, date=day(p.doc.date), supplier=p.supplier, goods=goods,
                                  total=money(p.doc.total, p.currency), posted=self.say("posted" if p.doc.posted else "not_posted")))
        return "\n".join(lines)

    def _rate(self, asked: Asked) -> str:
        rate = self.onec.usd_rate(asked.dates[1] if asked.dates else self.today)
        if rate is None:
            raise NeedHuman("курс доллара в 1С не найден")
        return self.say("rate", date=day(rate[0]), sum=money(rate[1]))
