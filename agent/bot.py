"""Бот: понять вопрос, взять данные из 1С, собрать ответ. Без нейросети и без платных сервисов."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, replace
from datetime import date

from . import clock
from .answers import RIGHT, TOPIC, Answers, NeedHuman
from .fixes import FREE, Fixes, find
from .guard import find_orders, hide_orders, mask
from .knowledge import Knowledge
from .names import Names
from .onec import OneCError
from .staff import TESTER, Person
from .store import Store
from .texts import say
from .understand import BY_ORDER, KINDS, Asked, Understanding, merge
from .words import language, tokens

log = logging.getLogger(__name__)

def neighbour(near) -> str:
    """Один и тот же номер заказа в последних сообщениях чата. Номеров несколько: пусто, угадывать нельзя."""
    for text in reversed(near):
        if orders := set(find_orders(text)):
            return orders.pop() if len(orders) == 1 else ""
    return ""


def pending(near, asked=()) -> str:
    """Просьба без номера, на которую человек теперь прислал один номер. asked: его прошлые сообщения."""
    for text in reversed(asked[-3:]):
        wish = find(text) if text in near else None
        if wish and not wish.orders and (wish.kind not in FREE or wish.kind == "цена"):
            return text
    return ""


REMEMBER = 8  # сколько прошлых сообщений человека учитывать
_ASKED = ("ask_seller", "ask_which", "ask_what", "ask_pay", "need_order", "ask_item")  # вопросы бота, на которые ждём ответ


@dataclass
class Decision:
    action: str  # reply: ответ готов, human: нужен человек, silent: отвечать не нужно
    topic: str = "другое"
    language: str = "ru"
    text: str = ""
    reason: str = ""
    solution: str = ""  # что бот нашёл в 1С по просьбе исправить: для рабочего чата


class Bot:
    def __init__(self, onec, store: Store, knowledge: Knowledge, names: Names | None = None, today=clock.today) -> None:
        self.onec, self.store, self.knowledge, self.today = onec, store, knowledge, today
        self.names = names or Names(onec)
        self.mind = Understanding(self.names, knowledge)

    async def decide(self, question: str, history: list[tuple[str, str]], chat_id: int, person: Person | None, near: tuple[str, ...] = (),
                     day: tuple[str, ...] = ()) -> Decision:
        """near: что писали в чате в последние минуты, обе стороны. Оттуда берётся номер заказа, если в просьбе его нет.
        day: то же за сутки, номер оттуда только догадка."""
        return await asyncio.to_thread(self._decide, question, history, chat_id, person, near, day)

    def _decide(self, question: str, history: list[tuple[str, str]], chat_id: int, person: Person | None, near: tuple[str, ...] = (),
                day: tuple[str, ...] = ()) -> Decision:
        now = [line.strip() for line in question.replace("[фото]", " ").splitlines() if line.strip() and not line.startswith("[прислал")]
        earlier = [text for role, text in history
                   if role == "user" and text not in question and not text.startswith("[")]
        lang = "ru"
        for text in [*earlier[-REMEMBER:], *now]:
            lang = language(text, lang)
        today = self.today()
        fix = self._fix(now, history, earlier, person, lang, today, near, day)
        if fix:
            return fix
        before = self._before(earlier, person)

        if not now:  # прислали только контакт: отвечаем на прошлый вопрос
            if before.kind not in BY_ORDER:
                return Decision("silent", language=lang, reason="прислан контакт без вопроса")
            asked = [before]
        else:
            asked = [self.mind.ask(line, today, bool(person)) for line in now]
        whole = self.mind.ask(" ".join(now), today, bool(person)) if len(now) > 1 else asked[0]
        if whole.kind and whole.has_slots and whole.kind not in RIGHT and whole.kind not in ("человек", "не умею") \
                and not whole.kind.startswith("знание"):
            whole = replace(whole, kind="")  # «салом, ON-26/00001»: важен заказ, а не приветствие

        kinds = [a.kind for a in asked if a.kind]
        if "человек" in kinds or whole.kind == "человек":
            return Decision("human", language=lang, reason="просят человека или действие в 1С")
        if "не умею" in kinds or whole.kind == "не умею":
            return Decision("human", language=lang, reason="бот этого не умеет")

        work = [a for a in asked if a.kind in RIGHT or a.kind.startswith("знание")]
        unclear = [a for a in asked if not a.kind and a.words >= 3 and not a.has_slots]
        if len({a.kind for a in work}) > 1:
            work = [merge(a, whole) if a.kind in RIGHT else a for a in work]
        elif work or whole.has_slots or before.has_slots and not whole.kind:
            work = [self._finish(whole if whole.kind in RIGHT or not work else merge(replace(whole, kind=""), work[0]), before, bool(person))]
            if not work[0].kind:
                work = []
        if not work:
            return self._talk(kinds, whole, lang, person)

        answers = Answers(self.onec, self.names, self.store, chat_id, person, lang, today)
        texts, topics = [], []
        try:
            for a in work:
                topics.append("общее" if a.kind.startswith("знание") else TOPIC.get(a.kind, a.kind))
                texts.append(self._known(a) if a.kind.startswith("знание") else answers.answer(a))
        except NeedHuman as reason:
            return Decision("human", topics[-1], lang, mask("\n\n".join(texts)), str(reason))
        except OneCError as error:
            log.warning("1С: %s", error)
            return Decision("human", topics[-1], lang, "", f"1С не ответила: {error}")
        text = mask("\n\n".join(texts))
        if unclear and len(asked) > 1:
            return Decision("human", topics[0], lang, text, "бот понял только часть сообщения")
        return Decision("reply", topics[0], lang, text)

    @staticmethod
    def _answering(history: list[tuple[str, str]]) -> str:
        """Бот задал вопрос по просьбе («какой продавец?»): вернуть саму просьбу, чтобы ответ не потерял смысл."""
        last = max((n for n, (role, _) in enumerate(history) if role != "user"), default=-1)
        questions = [say(lang, key, order="", names="").strip(" :?") for key in _ASKED for lang in ("ru", "uz_latn", "uz_cyrl")]
        if last < 0 or not any(question in history[last][1] for question in questions):
            return ""
        start = max((n for n in range(last) if history[n][0] != "user"), default=-1)
        return "\n".join(text for _, text in history[start + 1:last])

    def _fix(self, now, history, earlier, person: Person | None, lang: str, today: date, near=(), day=()) -> Decision | None:
        """Просьба исправить что-то в 1С: проверить и предложить решение. 1С не меняется."""
        text = "\n".join(now)
        wish = find(text)
        if wish is None or not wish.orders:
            asked = self._answering(history)
            wish = find(f"{asked}\n{text}") if asked and now else wish
        if wish and not wish.orders and earlier and not tokens(hide_orders(earlier[-1])):
            wish = find(f"{earlier[-1]}\n{text}")  # прошлым сообщением был один номер заказа
        if wish is None and find_orders(text) and len(tokens(hide_orders(text))) <= 1 and (asked := pending(near, earlier)):
            wish = find(f"{asked}\n{text}")  # сначала просьба, следом номер
        if wish is None:
            return None
        loose = not wish.orders and (wish.kind not in FREE or wish.kind == "цена")
        borrowed = neighbour(near) if loose else ""
        guessed = "" if borrowed or not loose else neighbour(day)
        if borrowed:
            wish = find(f"{borrowed}\n{text}") or wish
        try:
            found = Fixes(self.onec, self.names, today).solve(wish, person)
            if borrowed and wish.orders:  # номер угадан: первой строкой сказать какой, решать человеку
                found = replace(found, state="человек", lines=[("fix_near", {"order": borrowed}), *found.lines])
            elif guessed and found.lines and found.lines[0][0] == "need_order":  # проверено по 1С: за сутки угадывается меньше половины, поэтому только спросить
                found = replace(found, lines=[("ask_day", {"order": guessed})])
        except OneCError as error:
            log.warning("1С: %s", error)
            return Decision("human", language=lang, reason=f"просят исправить в 1С, 1С не ответила: {error}")
        solution, reply = mask(found.text("ru")), mask(found.text(lang))
        if person and TESTER in person.rights:
            tail = "" if found.state != "человек" else "\n" + say(lang, "by_human")
            return Decision("reply", found.topic, lang, f"{say(lang, 'test')}\n{reply}{tail}", f"просьба: {wish.kind}", solution)
        if person and found.state in ("решено", "вопрос") and ("склад" if found.topic == "склад" else "заказы") in person.rights:
            return Decision("reply", found.topic, lang, reply, f"просьба: {wish.kind}", solution)
        return Decision("human", found.topic, lang, "", f"просят исправить в 1С: {wish.kind}", solution)

    def _before(self, earlier: list[str], person: Person | None) -> Asked:
        """О чём шла речь до этого: прошлое сообщение, а если в нём не хватало темы, то и то, что перед ним."""
        found = Asked()
        for text in reversed(earlier[-REMEMBER:]):
            asked = self.mind.ask(text, self.today(), bool(person))
            if asked.kind in RIGHT or not asked.kind and asked.has_slots:
                found = merge(found, asked) if found.has_slots else asked
                if found.kind:
                    break
            elif asked.kind not in ("привет", "спасибо"):
                break
        return found

    @staticmethod
    def _finish(now: Asked, before: Asked, staff: bool) -> Asked:
        """Дополнить короткое сообщение прошлым вопросом или обычным смыслом: номер заказа это карточка, модель это склад."""
        if now.kind.startswith("знание"):
            return now
        if now.kind:
            if now.kind in BY_ORDER and not now.orders and not now.rest and not now.sellers:
                return merge(now, before)
            return now
        if not now.has_slots and not now.rest:
            return now
        fits = {"orders": BY_ORDER, "sellers": ("продажи", "заказы клиента"), "items": ("склад", "продажи"),
                "dates": ("продажи", "закупки", "курс")}
        given = [slot for slot in fits if getattr(now, slot)]
        if before.kind and now.words <= 6 and (
                all(before.kind in fits[slot] for slot in given) if given else before.kind in ("заказы клиента", "закупки", "продажи")):
            if not given:  # одно имя после «напишите имя клиента»
                return Asked(before.kind, before.score, dates=before.dates, rest=now.rest)
            return merge(now, before)
        if now.rest and len(now.rest) > 2:
            return now
        if now.orders:
            return merge(now, Asked("заказ" if staff else "долг"))
        model = any(c.isdigit() for word in now.items for c in word)
        if now.items and not now.sellers and not now.rest and now.words <= len(now.items) + model:  # написан один товар
            return merge(now, Asked("склад"))
        return now

    def _known(self, asked: Asked) -> str:
        answer = self.knowledge.answer(int(asked.kind.partition(":")[2]))
        if not answer:
            raise NeedHuman("вопрос есть в знаниях, но ответ не вписан")
        return answer

    def _talk(self, kinds: list[str], whole: Asked, lang: str, person: Person | None) -> Decision:
        kind = whole.kind or (kinds[0] if kinds and len(kinds) == 1 else "")
        if kind == "спасибо":
            return Decision("silent", language=lang, reason="благодарность")
        if kind == "кто ты":
            return Decision("reply", "общее", lang, say(lang, "robot"))
        if kind in ("привет", "помощь"):
            return Decision("reply", "общее", lang, self.help(lang, person))
        return Decision("human", language=lang, reason="бот не понял вопрос")

    @staticmethod
    def help(lang: str, person: Person | None) -> str:
        if person is None:
            return say(lang, "help_client")
        topics = [say(lang, f"topic_{right}") for right in ("продажи", "заказы", "склад", "закупки") if right in person.rights]
        return say(lang, "help", topics="\n".join([*topics, say(lang, "topic_курс")]))

    def teach(self, question: str, kind: str) -> str:
        """«= склад» в рабочем чате: запомнить, что такой вопрос про склад. Возвращает записанный пример."""
        return self.mind.teach(mask(question), kind, self.today()) if kind in KINDS else ""
