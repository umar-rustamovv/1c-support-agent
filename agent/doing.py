"""Единственное место в программе, которое меняет документы 1С: сменить продавца, сделать возврат, отменить проведение,
перенести оплату, убрать доставку.
Сам бот этот файл не вызывает, только человек командой. Всё, кроме смены продавца, внизу, на настоящей базе ещё НЕ пробовали.

Смена продавца.

Порядок: проверить, сохранить копию, перепровести БЕЗ изменений (проба), поменять одно поле, перепровести, сверить.
Проба нужна, потому что запись без проведения сбрасывает в 1С поле «Согласован»: 25.12.2026 на ON-26/09364 провести
не вышло, и поле осталось сброшенным. Не прошла проба: ничего не меняем. Не сошлось потом: вернуть как было.
Запускается только командой человека: python -m agent seller НОМЕР_ЗАКАЗА "Новый продавец" ["Прежний продавец"] [--login]
--login: один раз войти в 1С под своим аккаунтом, вместо сохранённого (login1c.bat).
--epos: если 1С отказалась провести, и только тогда, выключить EPOS на саму запись и сразу включить, см. epos.py.
"""
from __future__ import annotations

import json
import time
from collections import Counter
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date
from getpass import getpass
from pathlib import Path
from urllib.parse import quote

import requests

from . import clock, session
from .config import DATA
from .epos import NoSwitch, find
from .onec import ORDERS, OneCError
from .onec_staff import ITEMS, RETURNS, SALES, SHIPMENTS
from .moves import moved
from .returns import body, clean, is_delivery, no_delivery, pick, receipt, unlike

FIELD = "Менеджер_Key"
ACCEPT = "Document_ПриходныйОрдерНаТовары"
LOGIN = DATA / "1c.bin"
WAIT, STEP = 60, 5  # секунд ждать, пока 1С подтянет связанные документы


class NotDone(Exception):
    """Не сделано. Текст говорит почему и в каком состоянии осталась 1С."""


class Refused(OneCError):
    """1С не провела документ, хотя запрос поняла и права есть."""


@dataclass(frozen=True)
class Done:
    order: str
    sale: str
    old: str
    new: str
    changed: bool  # False: уже стоял нужный продавец
    moves: int
    copy: str = ""


def writer(cfg, path: Path = LOGIN):
    """Подключение для записи под сохранённым аккаунтом. Логин отчётов сюда не подходит: ему намеренно дано только чтение."""
    from .onec_staff import StaffOneC
    try:
        saved = session.load(path, personal=True)
    except OSError as error:
        raise NotDone(f"{error}. 1С не изменена") from None
    if not saved:
        raise NotDone("нет входа в 1С для записи, запустите login1c.bat. 1С не изменена")
    return StaffOneC(cfg.odata_url, *json.loads(saved))


def save_login(cfg, ask=input, hidden=getpass, path: Path = LOGIN) -> str:
    """Спросить логин и пароль 1С, проверить чтением и только потом сохранить зашифрованными."""
    onec = writer_once(cfg, ask, hidden)
    count = len(onec.sellers())  # неверный пароль: здесь будет OneCError, и ничего не сохранится
    try:
        epos = ", ".join(f"«{s.title}» {'включён' if s.on else 'ВЫКЛЮЧЕН'}" for s in find(onec)[0])
    except NoSwitch as reason:
        epos = f"НЕ ВИДЕН ({reason})"
    user, password = (part.decode() for part in onec.session.auth)
    session.save(json.dumps([user, password]), path, personal=True)
    return f"аккаунт {user}, сотрудников видно {count}, переключатель EPOS: {epos}"


def writer_once(cfg, ask=input, hidden=getpass):
    """Разовый вход под аккаунтом человека, который сидит за клавиатурой. Логин и пароль нигде не сохраняются."""
    from .onec_staff import StaffOneC
    user = ask("Ваш логин в 1С: ").strip()
    password = hidden("Ваш пароль в 1С (при вводе не виден): ")
    if not (user and password):
        raise NotDone("логин или пароль не введены. 1С не изменена")
    return StaffOneC(cfg.odata_url, user, password)


class Writing:
    """Запись в 1С. Без повторов: второй раз писать вслепую нельзя."""
    onec: object

    def _send(self, method: str, url: str, what: str, body: dict | None = None, version: str = "") -> dict:
        headers = {"Accept": "application/json", **({"If-Match": version} if version else {})}
        try:
            answer = self.onec.session.request(method, self.onec.base + url, json=body, headers=headers, timeout=60)
        except requests.RequestException as problem:
            raise OneCError(f"нет ответа от 1С ({type(problem).__name__})") from None
        if answer.status_code in (401, 403):
            raise OneCError(f"у пользователя 1С нет прав на изменение {what} ({answer.status_code})")
        if not answer.ok:
            answer.encoding = "utf-8"
            try:
                reason = answer.json()["odata.error"]["message"]["value"]
            except (ValueError, KeyError, TypeError):
                reason = "без пояснения"
            if "прав доступа" in str(reason):  # так 1С отвечает, когда запись не разрешена
                raise OneCError(f"у пользователя 1С нет прав на изменение {what}")
            kind = Refused if "е удалось провести" in str(reason) else OneCError
            raise kind(f"1С ответила {answer.status_code}: {' '.join(str(reason).split())[:300]}")
        try:
            return answer.json()
        except (ValueError, AttributeError):
            return {}


class SellerChange(Writing):
    def __init__(self, onec, folder: Path = DATA / "копии", today=clock.today, sleep=time.sleep, pause=None) -> None:
        """pause: запасной способ, если 1С отказалась провести (выключить EPOS на время записи)."""
        self.onec, self.folder, self.today, self.sleep, self.pause = onec, folder, today, sleep, pause

    # ── чтение ──
    def _document(self, ref: str) -> dict:
        return self.onec.get(SHIPMENTS, filter=f"Ref_Key eq guid'{ref}'")[0]

    def _moves(self, order_ref: str) -> list[dict]:
        return self.onec.get(SALES, filter=f"ЗаказКлиента eq cast(guid'{order_ref}', '{ORDERS}') and Active eq true")

    @staticmethod
    def _sums(moves: list[dict]) -> Counter:
        """Движения без продавца: после замены они должны остаться теми же."""
        return Counter((m["Recorder_Type"], m["Period"], str(m.get("Количество")), str(m.get("СуммаВыручки"))) for m in moves)

    @staticmethod
    def _behind(moves: list[dict], seller: str) -> list[dict]:
        """Движения не на этом продавце. Строки себестоимости не в счёт: их пишет отдельный расчёт 1С, а не проведение.
        25.12.2026 из-за такой строки программа отменила удачную замену."""
        return [m for m in moves if m[FIELD] != seller and not m.get("РасчетСебестоимости")]

    # ── запись ──
    def _write(self, method: str, ref: str, tail: str = "", body: dict | None = None, version: str = "") -> None:
        self._send(method, f"{quote(SHIPMENTS)}(guid'{ref}'){tail}", "реализаций", body, version)

    def _put(self, ref: str, seller: str, version: str = "") -> None:
        self._write("PATCH", ref, "?$format=json", {FIELD: seller}, version)

    def _post(self, ref: str) -> None:
        self._write("POST", ref, "/Post?PostingModeOperational=false")

    # ── работа ──
    def run(self, number: str, new_name: str, old_name: str = "") -> Done:
        deal, sellers = self.onec.deal(number), self.onec.sellers()
        if deal is None:
            raise NotDone(f"заказ {number} не найден, 1С не изменена")
        refs = [ref for ref, name in sellers.items() if name == new_name]
        if len(refs) != 1:
            raise NotDone(f"продавцов с именем «{new_name}»: {len(refs)}, нужен ровно один. 1С не изменена")
        rows = self.onec.get(SHIPMENTS, filter=f"ЗаказКлиента eq cast(guid'{deal.order.ref}', '{ORDERS}') and DeletionMark eq false and Posted eq true")
        if len(rows) != 1:
            raise NotDone(f"проведённых реализаций у заказа: {len(rows)}, нужна ровно одна. 1С не изменена")
        before, new = rows[0], refs[0]
        ref, old, sale = before["Ref_Key"], before[FIELD], str(before["Number"]).strip()
        moves = self._moves(deal.order.ref)
        if old == new and not self._behind(moves, new):
            return Done(number, sale, new_name, new_name, False, len(moves))
        if old_name and sellers.get(old) != old_name:
            raise NotDone(f"в реализации стоит «{sellers.get(old, '?')}», а ожидали «{old_name}». 1С не изменена")
        if str(before["Date"])[:7] != f"{self.today():%Y-%m}":
            raise NotDone("реализация за прошлый месяц, решает человек. 1С не изменена")

        self.folder.mkdir(parents=True, exist_ok=True)
        copy = self.folder / f"{number.replace('/', '_')} {clock.now():%Y-%m-%d %H-%M-%S}.json"
        copy.write_text(json.dumps({"реализация": before, "движения": moves}, ensure_ascii=False, indent=1), encoding="utf-8")

        order_ref, hold, problem = deal.order.ref, nullcontext, ""
        try:  # проба: может ли этот пользователь вообще провести документ
            self._post(ref)
        except Refused as error:
            if self.pause is None:
                raise NotDone(f"проба не прошла: {error}. Продавца не менял, 1С не изменена") from None
            hold = self.pause  # обычным способом не вышло, только теперь с выключенным EPOS
        except OneCError as error:
            raise NotDone(f"проба не прошла: {error}. Продавца не менял, 1С не изменена") from None
        if hold is nullcontext:
            problem = self._differs(before, old, moves, order_ref)
            if problem:
                raise NotDone(f"документ меняется уже от одного перепроведения: {problem}. Продавца не менял, проверьте реализацию в 1С")
        version = self._document(ref)["DataVersion"]
        try:
            with hold():  # здесь только записи: чем короче, тем меньше EPOS выключен
                self._put(ref, new, version)
                self._post(ref)
        except OneCError as error:
            problem = str(error)
            try:
                now = self._document(ref)
                untouched = now[FIELD] == old and not self._changed(before, now)
            except OneCError:
                untouched = False
            if untouched:
                raise NotDone(f"{problem}. Продавца не менял, 1С не изменена") from None
        try:
            problem = problem or self._differs(before, new, moves, order_ref)
        except OneCError as error:
            problem = str(error)
        if problem:
            self._undo(before, moves, order_ref, problem, hold)
        return Done(number, sale, sellers.get(old, "?"), new_name, True, len(moves), copy.name)

    @staticmethod
    def _changed(before: dict, after: dict) -> list[str]:
        """Поля документа, кроме продавца, которые стали другими. «Согласован» проведение ставит само: это не поломка."""
        return [k for k, v in before.items() if k not in (FIELD, "DataVersion") and "navigation" not in k and not isinstance(v, (list, dict))
                and after.get(k) != v and not (k == "Согласован" and after.get(k) is True)]

    def _differs(self, before: dict, new: str, moves: list[dict], order_ref: str) -> str:
        """Пусто: всё как надо. Иначе что не сошлось."""
        after = self._document(before["Ref_Key"])
        if after[FIELD] != new or not after["Posted"]:
            return "продавец в реализации не поменялся или она не проведена"
        changed = self._changed(before, after)
        if changed:
            return "в реализации изменились другие поля: " + ", ".join(changed[:5])
        for left in range(WAIT, -1, -STEP):
            now = self._moves(order_ref)
            if self._sums(now) == self._sums(moves) and not self._behind(now, new):
                return ""
            if left:
                self.sleep(STEP)
        if self._sums(now) != self._sums(moves):
            return "после проведения изменились суммы продаж"
        wrong = Counter(m["Recorder_Type"].split("_")[-1] for m in self._behind(now, new))
        return "прежний продавец остался в движениях: " + ", ".join(f"{name} {n}" for name, n in wrong.items())

    def _undo(self, before: dict, moves: list[dict], order_ref: str, why: str, hold=nullcontext) -> None:
        """Вернуть прежнего продавца и честно сказать, что вернулось, а что нет."""
        ref, old = before["Ref_Key"], before[FIELD]
        try:
            with hold():
                for step in (lambda: self._put(ref, old), lambda: self._post(ref)):
                    try:
                        step()
                    except OneCError as error:
                        why += f"; при возврате: {error}"
        except NoSwitch as error:
            why += f"; при возврате: {error}"
        try:
            now, after = self._moves(order_ref), self._document(ref)
        except OneCError as error:
            raise NotDone(f"{why}. ВНИМАНИЕ: не смог проверить, что осталось ({error}), посмотрите реализацию в 1С руками") from None
        same = after[FIELD] == old and after["Posted"] and self._sums(now) == self._sums(moves) \
            and Counter(m[FIELD] for m in now) == Counter(m[FIELD] for m in moves)
        changed = self._changed(before, after)
        if same and not changed:
            raise NotDone(f"{why}. Вернул прежнего продавца, 1С как была")
        if same:
            raise NotDone(f"{why}. Продавец и продажи прежние, но сбились поля: {', '.join(changed[:5])}. "
                          "Откройте реализацию в 1С и нажмите «Провести»")
        raise NotDone(f"{why}. ВНИМАНИЕ: вернуть как было не вышло, проверьте реализацию в 1С руками")


# ── возврат и отмена ──
@dataclass(frozen=True)
class Made:
    order: str
    what: str  # что сделано, словами
    number: str
    copy: str


class Undoing(Writing):
    """Возврат реализации, приёмка товара, отмена проведения. Документы не удаляет никогда: свой неудачный помечает на удаление."""

    def __init__(self, onec, folder: Path = DATA / "копии", today=clock.today, now=clock.now, pause=None) -> None:
        self.onec, self.folder, self.today, self.now, self.pause = onec, folder, today, now, pause

    def _one(self, entity: str, ref: str) -> dict:
        return self.onec.get(entity, filter=f"Ref_Key eq guid'{ref}'")[0]

    def _act(self, entity: str, ref: str, action: str) -> None:
        tail = "/Post?PostingModeOperational=false" if action == "Post" else "/Unpost"
        self._send("POST", f"{quote(entity)}(guid'{ref}'){tail}", "документов", None)

    def _keep(self, number: str, **what) -> str:
        self.folder.mkdir(parents=True, exist_ok=True)
        copy = self.folder / f"{number.replace('/', '_')} {self.now():%Y-%m-%d %H-%M-%S}.json"
        copy.write_text(json.dumps(what, ensure_ascii=False, indent=1), encoding="utf-8")
        return copy.name

    def _deal(self, number: str):
        deal = self.onec.deal(number)
        if deal is None:
            raise NotDone(f"заказ {number} не найден, 1С не изменена")
        return deal

    def _sale(self, deal) -> dict:
        rows = self.onec.get(SHIPMENTS, filter=f"ЗаказКлиента eq cast(guid'{deal.order.ref}', '{ORDERS}') and DeletionMark eq false and Posted eq true")
        if len(rows) != 1:
            raise NotDone(f"проведённых реализаций у заказа: {len(rows)}, нужна ровно одна. 1С не изменена")
        return rows[0]

    def _rides(self, sale: dict) -> set[str]:
        return {ref for ref, name in self.onec.names(ITEMS, [line["Номенклатура_Key"] for line in sale["Товары"]]).items() if is_delivery(name)}

    def plan(self, number: str, delivery: bool = False, imeis=()) -> tuple[dict, dict]:
        """Реализация и готовый возврат. Ничего не пишет. delivery: доставка была, вернуть только товар. imeis: вернуть только эти штуки."""
        deal = self._deal(number)
        sale = self._sale(deal)
        if backs := self.onec.returned(deal.order):
            raise NotDone(f"возврат уже есть: {', '.join('№' + b.number for b in backs)}. 1С не изменена")
        rides = self._rides(sale)
        if rides and not delivery and not imeis:
            raise NotDone("в реализации есть доставка. Не уехала: сначала убрать её из заказа и реализации. Уехала: добавьте --delivery. 1С не изменена")
        try:
            part = pick(sale, imeis) if imeis else None
        except ValueError as reason:
            raise NotDone(f"{reason}. 1С не изменена") from None
        return sale, body(sale, sale[FIELD], self.now(), rides, float(self.onec.owed(deal.order)), part, imeis)

    def goods_back(self, number: str, delivery: bool = False, imeis=()) -> Made:
        """Возврат товаров от клиента: создать, сверить, провести, сверить."""
        sale, made = self.plan(number, delivery, imeis)
        copy = self._keep(number, реализация=sale, возврат=made)
        return self._create(RETURNS, made, number, copy, "возврат", {"СтатусУказанияСерий"})

    def accept(self, number: str) -> Made:
        """Приходный ордер по проведённому возврату: товар на складе. Только когда товар на самом деле там."""
        deal = self._deal(number)
        sale = self._sale(deal)
        backs = self.onec.get(RETURNS, filter=f"ДокументРеализации eq cast(guid'{sale['Ref_Key']}', '{SHIPMENTS}') and DeletionMark eq false and Posted eq true")
        if len(backs) != 1:
            raise NotDone(f"проведённых возвратов у заказа: {len(backs)}, нужен ровно один. 1С не изменена")
        link = f"Распоряжение eq cast(guid'{backs[0]['Ref_Key']}', '{RETURNS}') and DeletionMark eq false"
        if self.onec.get(ACCEPT, filter=link, select="Ref_Key"):
            raise NotDone("приходный ордер по этому возврату уже есть. 1С не изменена")
        made = receipt(backs[0], backs[0][FIELD], self.now())
        return self._create(ACCEPT, made, number, self._keep(number, возврат=backs[0], ордер=made), "приходный ордер", {"СтатусУказанияСерий"})

    def _create(self, entity: str, made: dict, number: str, copy: str, what: str, but: set[str]) -> Made:
        try:
            ref = self._send("POST", f"{quote(entity)}?$format=json", "документов", made).get("Ref_Key")
        except OneCError as error:
            if "нет ответа" in str(error):
                raise NotDone(f"{error}. ВНИМАНИЕ: документ «{what}» мог успеть создаться, посмотрите в 1С по заказу {number}") from None
            raise NotDone(f"{what} не создался: {error}. 1С не изменена") from None
        if not ref:
            raise NotDone(f"1С не сказала, какой документ создала. ВНИМАНИЕ: найдите «{what}» по заказу {number} в 1С")
        try:
            if wrong := unlike(made, self._one(entity, ref), but):
                raise OneCError("1С записала не то, что просили: " + ", ".join(wrong[:5]))
            try:
                self._act(entity, ref, "Post")
            except Refused:
                if self.pause is None:
                    raise
                with self.pause():  # обычным способом не вышло, только теперь с выключенным EPOS
                    self._act(entity, ref, "Post")
            after = self._one(entity, ref)
            if not after["Posted"]:
                raise OneCError("документ не проведён")
            if wrong := unlike(made, after, but):
                raise OneCError("после проведения изменились: " + ", ".join(wrong[:5]))
        except (OneCError, NoSwitch) as error:
            self._drop(entity, ref, f"{what}: {error}")
        return Made(number, what, str(after["Number"]).strip(), copy)

    def _drop(self, entity: str, ref: str, why: str) -> None:
        """Убрать за собой: отменить проведение и пометить на удаление СВОЙ документ."""
        try:
            if self._one(entity, ref)["Posted"]:
                self._act(entity, ref, "Unpost")
            self._send("PATCH", f"{quote(entity)}(guid'{ref}')?$format=json", "документов", {"DeletionMark": True})
            left = self._one(entity, ref)
            clean = left["DeletionMark"] and not left["Posted"]
        except OneCError as error:
            clean, why = False, f"{why}; при отмене: {error}"
        raise NotDone(f"{why}. " + ("Свой документ пометил на удаление, остальное в 1С не тронуто" if clean
                                    else "ВНИМАНИЕ: документ остался в 1С, проверьте руками"))

    def call_off(self, number: str, amount=None) -> Made:
        """Отменить проведение: заказа без реализации или, если названа сумма, одной ошибочной оплаты."""
        deal = self._deal(number)
        papers = [p for p in self.onec.papers(deal.order) if p.posted]
        if amount is None:
            if any(s.posted for s in deal.shipments):
                raise NotDone("у заказа есть реализация, нужен возврат, а не отмена. 1С не изменена")
            if papers:
                raise NotDone("на заказе есть оплата, сначала решить, куда деньги. 1С не изменена")
            if not deal.posted:
                raise NotDone("заказ уже не проведён, менять нечего")
            entity, ref, what = ORDERS, deal.order.ref, "отмена проведения заказа"
        else:
            hits = [p for p in papers if not p.back and abs(p.amount - amount) < 1]
            if len(hits) != 1:
                raise NotDone(f"проведённых оплат на эту сумму: {len(hits)}, нужна ровно одна. 1С не изменена")
            if (hits[0].date.year, hits[0].date.month) != (self.today().year, self.today().month):
                raise NotDone("оплата за прошлый месяц, решает человек. 1С не изменена")
            entity, ref, what = hits[0].entity, hits[0].ref, "отмена проведения оплаты"
        before = self._one(entity, ref)
        copy = self._keep(number, документ=before)
        try:
            self._act(entity, ref, "Unpost")
            after = self._one(entity, ref)
        except OneCError as error:
            raise NotDone(f"{what}: {error}. Проверьте в 1С, проведён ли документ №{str(before['Number']).strip()}") from None
        if after["Posted"]:
            raise NotDone(f"{what}: документ №{str(before['Number']).strip()} остался проведённым, 1С не изменена")
        return Made(number, what, str(before["Number"]).strip(), copy)

    # ── перенести оплату, убрать доставку: правка готовых документов ──
    def move_plan(self, old: str, new: str, amount=None) -> list[tuple[str, dict, dict]]:
        """[(вид документа, платёж как есть, что в нём поменять)]. Ничего не пишет. amount: одна сумма, без неё все оплаты заказа."""
        a, b = self._deal(old), self._deal(new)
        paid = [p for p in self.onec.papers(a.order) if p.posted and not p.back]
        if amount is None:
            chosen = [(p, None) for p in paid]
        else:
            same, bigger = [p for p in paid if abs(p.amount - amount) < 1], [p for p in paid if p.amount > amount]
            chosen = [(same[-1], None)] if same else [(bigger[-1], float(amount))] if bigger else []
        if not chosen:
            raise NotDone(f"на {old} нет такой оплаты. 1С не изменена")
        if any((p.date.year, p.date.month) != (self.today().year, self.today().month) for p, _ in chosen):
            raise NotDone("оплата за прошлый месяц, решает человек. 1С не изменена")
        there = self._one(ORDERS, b.order.ref)
        plan = []
        for paper, part in chosen:
            before = self._one(paper.entity, paper.ref)
            try:
                change = moved(before, a.order.ref, there, part)
            except ValueError as reason:
                raise NotDone(f"платёж №{paper.number}: {reason}. 1С не изменена") from None
            if before["Контрагент_Key"] != there["Контрагент_Key"]:
                raise NotDone("у заказов разные клиенты, решает человек. 1С не изменена")
            plan.append((paper.entity, before, change))
        return plan

    def move(self, old: str, new: str, amount=None) -> Made:
        plan = self.move_plan(old, new, amount)
        return self._rewrite(plan, old, f"оплата перенесена на {new}")

    def ride_plan(self, number: str) -> list[tuple[str, dict, dict]]:
        """Реализация и заказ без доставки. Сначала реализация: заказ не отменит строку, по которой ещё числится отгрузка."""
        deal = self._deal(number)
        sale, order = self._sale(deal), self._one(ORDERS, deal.order.ref)
        if self.onec.returned(deal.order):
            raise NotDone("по заказу уже есть возврат, решает человек. 1С не изменена")
        if str(sale["Date"])[:7] != f"{self.today():%Y-%m}":
            raise NotDone("реализация за прошлый месяц, решает человек. 1С не изменена")
        try:
            asked, sold = no_delivery(order, sale, self._rides(sale))
        except ValueError as reason:
            raise NotDone(f"{reason}. 1С не изменена") from None
        return [(SHIPMENTS, sale, sold), (ORDERS, order, asked)]

    def no_ride(self, number: str) -> Made:
        return self._rewrite(self.ride_plan(number), number, "доставка убрана")

    def _rewrite(self, plan: list[tuple[str, dict, dict]], number: str, what: str) -> Made:
        """Проба без изменений, правка, проведение, сверка. Не сошлось: вернуть все документы как были."""
        copy = self._keep(number, документы=[before for _, before, _ in plan])
        hold = nullcontext
        for entity, before, _ in plan:
            try:
                self._act(entity, before["Ref_Key"], "Post")
            except Refused as error:
                if self.pause is None:
                    raise NotDone(f"проба не прошла: {error}. Ничего не менял") from None
                hold = self.pause  # обычным способом не вышло, только теперь с выключенным EPOS
            except OneCError as error:
                raise NotDone(f"проба не прошла: {error}. Ничего не менял") from None
            if wrong := self._shifted(entity, before):
                raise NotDone(f"документ №{str(before['Number']).strip()} меняется уже от одного перепроведения: {', '.join(wrong[:5])}. Ничего не менял, проверьте его в 1С")
        touched = []
        try:
            for entity, before, change in plan:
                ref = before["Ref_Key"]
                version = self._one(entity, ref).get("DataVersion", "")
                touched.append((entity, before, change))
                with hold():
                    self._put(entity, ref, change, version)
                    self._act(entity, ref, "Post")
                self._same(entity, before, change)
        except (OneCError, NoSwitch) as error:
            self._restore(touched, f"{what}: {error}", hold)
        return Made(number, what, ", ".join(str(before["Number"]).strip() for _, before, _ in plan), copy)

    def _put(self, entity: str, ref: str, change: dict, version: str = "") -> None:
        self._send("PATCH", f"{quote(entity)}(guid'{ref}')?$format=json", "документов", change, version)

    def _shifted(self, entity: str, want: dict) -> list[str]:
        """Поля документа, которые в 1С не такие, как в want. «Согласован» проведение ставит само: это не поломка."""
        after = self._one(entity, want["Ref_Key"])
        full = {name: [clean(row) for row in value] if isinstance(value, list) else value for name, value in clean(want).items()}
        wrong = unlike(full, after, {"DataVersion"} | ({"Согласован"} if after.get("Согласован") is True else set()))
        return wrong + ([] if str(after.get("Date")) == str(want.get("Date")) else ["Date"])

    def _same(self, entity: str, before: dict, change: dict) -> None:
        """В документе поменялось только то, что просили, и он проведён."""
        after = self._one(entity, before["Ref_Key"])
        if not after["Posted"]:
            raise OneCError(f"документ №{str(after['Number']).strip()} не проведён")
        if wrong := self._shifted(entity, before | change):
            raise OneCError(f"в документе №{str(after['Number']).strip()} не то, что просили: " + ", ".join(wrong[:5]))

    def _restore(self, touched: list[tuple[str, dict, dict]], why: str, hold=nullcontext) -> None:
        left = []
        for entity, before, change in reversed(touched):  # в обратном порядке, как меняли
            ref = before["Ref_Key"]
            try:
                names = set(change) | {name.partition(":")[0].partition(".")[0] for name in self._shifted(entity, before)} - {"Posted"}
                was = {name: [clean(row) for row in before[name]] if isinstance(before[name], list) else before[name] for name in names if name in before}
                with hold():
                    self._put(entity, ref, was)
                    self._act(entity, ref, "Post")
                self._same(entity, before, {})
            except (OneCError, NoSwitch) as error:
                left.append(f"№{str(before['Number']).strip()} ({error})")
        raise NotDone(f"{why}. " + (f"ВНИМАНИЕ: не вернулось как было: {'; '.join(left)}. Проверьте в 1С руками" if left else "Вернул как было"))
