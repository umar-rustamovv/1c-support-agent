"""EPOS (онлайн-чеки) в 1С: выключить на время проведения и сразу включить обратно.

Пока EPOS включён, 1С не даёт перепровести реализацию, по которой чек уже выбит (со слов пользователя, 25.12.2026).
Это запасной способ: сначала программа проводит как обычно, EPOS трогает только после отказа 1С.
Переключатель общий на всю фирму, поэтому выключен он только на сами записи в 1С, а включается при любом исходе.
Если переключателей в 1С несколько, выбирает человек.
"""
from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import dataclass
from urllib.parse import quote

import requests

from .onec import OneCError

CONSTANT, REGISTER = "Constant_RD_ИспользоватьОнлайнЧек", "InformationRegister_RD_EPOSНастройки"
TRIES, STEP = 8, 2  # сколько раз пытаться включить обратно и пауза между попытками, секунд


class NoSwitch(Exception):
    """EPOS не выключен. В 1С ничего не менялось."""


@dataclass(frozen=True)
class Switch:
    title: str
    address: str  # адрес одной записи в OData
    field: str
    value: object  # как 1С отдала: True или "true"

    @property
    def on(self) -> bool:
        return str(self.value).lower() == "true"

    def body(self, on: bool) -> dict:
        return {self.field: on if isinstance(self.value, bool) else str(on).lower()}


def find(onec) -> tuple[list[Switch], list[str]]:
    """Переключатели «да/нет» и имена остальных настроек. Значения остальных не показываем: там бывают ключи."""
    switches, others, errors = [], [], []
    try:
        for row in onec.get(CONSTANT):
            switches.append(Switch("Использовать онлайн-чек", f"{CONSTANT}({row.get('SurrogateKey', 0)})", "Value", row["Value"]))
    except OneCError as error:
        errors.append(str(error))
    try:
        for row in onec.get(REGISTER):
            name, value = str(row["ВидОперации"]), row.get("Значение")
            if isinstance(value, bool) or "oolean" in str(row.get("Значение_Type")):
                key = name.replace("'", "''")
                switches.append(Switch(f"Настройки EPOS: {name}", f"{REGISTER}(ВидОперации='{key}')", "Значение", value))
            else:
                others.append(name)
    except OneCError as error:
        errors.append(str(error))
    if not switches:
        raise NoSwitch("; ".join(errors) or "в 1С не нашлось переключателя EPOS вида «да/нет»")
    return switches, others


def choose(switches: list[Switch], others: list[str], ask=input, say=print) -> Switch:
    if len(switches) == 1:
        return switches[0]
    say("Что выключать на время проведения?")
    for number, switch in enumerate(switches, 1):
        say(f"  {number}. {switch.title}: сейчас {'ВКЛЮЧЕНО' if switch.on else 'выключено'}")
    if others:
        say("  (есть ещё настройки, но это не переключатели: " + ", ".join(others) + ")")
    answer = ask("Номер (просто Enter: ничего не делать): ").strip()
    if not (answer.isdigit() and 1 <= int(answer) <= len(switches)):
        raise NoSwitch("переключатель EPOS не выбран")
    return switches[int(answer) - 1]


class Epos:
    def __init__(self, onec, switch: Switch, say=print, sleep=time.sleep) -> None:
        self.onec, self.switch, self.say, self.sleep = onec, switch, say, sleep
        self.left_off = False  # True: включить обратно не вышло

    @contextmanager
    def pause(self):
        if not self.switch.on:  # выключили до нас: не наше, не трогаем
            yield
            return
        started = time.monotonic()
        try:
            self._write(False)  # без проверочного чтения: каждая секунда на счету
        except OneCError as error:
            self.turn_on()  # ответа могло не быть, а выключиться он мог
            raise NoSwitch(f"не смог выключить EPOS: {error}") from None
        except BaseException:
            self.turn_on()
            raise
        try:
            self.say("EPOS выключен")
            yield
        finally:
            if self.turn_on():
                self.say(f"EPOS был выключен {time.monotonic() - started:.1f} с")

    def turn_on(self) -> bool:
        for attempt in range(TRIES):
            try:
                self._write(True)
                if self._read():
                    self.left_off = False
                    self.say("EPOS включён")
                    return True
            except OneCError:
                pass
            if attempt < TRIES - 1:
                self.sleep(STEP)
        self.left_off = True
        self.say(f"!!! EPOS НЕ ВКЛЮЧИЛСЯ. Включите руками в 1С прямо сейчас: «{self.switch.title}»")
        return False

    def _url(self) -> str:
        return f"{self.onec.base}{quote(self.switch.address, safe='()=')}?$format=json"

    def _ask(self, method: str, body: dict | None = None):
        try:
            answer = self.onec.session.request(method, self._url(), json=body, headers={"Accept": "application/json"}, timeout=20)
        except requests.RequestException as problem:
            raise OneCError(f"нет ответа от 1С ({type(problem).__name__})") from None
        if not answer.ok:
            raise OneCError(f"1С ответила {answer.status_code}")
        return answer

    def _read(self) -> bool:
        return str(self._ask("GET").json().get(self.switch.field)).lower() == "true"

    def _write(self, on: bool) -> None:
        self._ask("PATCH", self.switch.body(on))
