"""Режим «следить»: бот молча смотрит личные чаты и учится. Никому не пишет и ничего не отмечает.

Запрет стоит на самом подключении (QuietClient): к Telegram проходят только запросы на чтение,
поэтому отправить сообщение, поставить «прочитано» или «печатает…» нельзя даже из-за ошибки в программе.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

from telethon import TelegramClient, events
from telethon.tl.types import User

from . import clock, photos
from .asks import is_request
from .bot import Bot
from .config import ROOT, Config
from .fixes import find, plain
from .guard import find_orders, hide_orders, mask
from .staff import RIGHTS, Person
from .store import Store
from .tasks import GREETING, KINDS, NUMBER, ON_PHOTO, TALK, UNKNOWN, make_tasks, relearn, remember
from .words import latin, tokens

log = logging.getLogger(__name__)

REPORT, TASKS = ROOT / "НАБЛЮДЕНИЯ.md", "ЗАДАЧИ.md"
GAP, QUIET = 120, 45  # секунд: пауза, после которой это уже другая просьба; тишина, после которой просьба закончена
FIRST_HOURS, HISTORY, ANSWER_HOURS = 12, 20, 12
NEAR, DAY = 15 * 60, 24 * 3600  # за сколько секунд до просьбы искать номер заказа в переписке
MISSED_DAYS = 14  # если программа долго не работала, дочитать не дальше этого
THINK_EVERY, REPORT_EVERY, CATCH_UP_EVERY = 20, 600, 1800

PHOTO = "только фото или голос"

_SECRET = re.compile(r"(?i)парол|parol|passw|pasvord|логин|\blogin|пин.?код|\bpin.?kod")
_PHONE = re.compile(r"(?<!\d)(?:\+?998[ -]?\(?\d{2}|\(?(?:9\d|88|33|77|55|50|20|71|78))\)?[ -]?\d{3}[ -]?\d{2}[ -]?\d{2}(?!\d)")
HIDDEN, NO_TEXT, PHONE = "[скрыто: похоже на пароль]", "[фото или голос]", "[телефон]"


class Forbidden(RuntimeError):
    """Программа попыталась что-то изменить в Telegram в режиме «следить»."""


class QuietClient(TelegramClient):
    """Пропускает только чтение."""

    async def _call(self, sender, request, *args, **kwargs):
        for one in request if isinstance(request, (list, tuple)) else [request]:
            name = type(one).__name__
            if not name.startswith(("Get", "Resolve")):
                raise Forbidden(f"режим «следить»: запрос {name} не отправлен")
        return await super()._call(sender, request, *args, **kwargs)


def hide(text: str, before: str = "") -> str:
    """Пароли, карты, паспорта и телефоны в базу не попадают. before: прошлое сообщение этого чата."""
    if _SECRET.search(text):
        return HIDDEN
    if before == HIDDEN and len(text.split()) <= 2 and re.search(r"\d", text):
        return HIDDEN  # сам пароль часто шлют следующим сообщением
    return _PHONE.sub(PHONE, mask(text))


class Watcher:
    def __init__(self, client, cfg: Config, store: Store, bot: Bot, accepts, read, report: Path = REPORT) -> None:
        """accepts(user): следить ли за этим собеседником. read(message): вид и текст сообщения."""
        self.client, self.cfg, self.store, self.bot = client, cfg, store, bot
        self._eyes = asyncio.Lock()
        self.accepts, self.read, self.report, self.tasks = accepts, read, report, report.with_name(TASKS)

    # ── видеть ──
    def _follows(self, user) -> bool:
        return isinstance(user, User) and self.accepts(user) and user.id not in self.cfg.exclude_ids

    def see(self, message, user: User) -> None:
        kind, text = self.read(message)
        if kind == "skip" or self._bots_own(message, text):
            return
        text = hide(text, self.store.watched_before(user.id, message.id)) if text else NO_TEXT
        name = " ".join(filter(None, [user.first_name, user.last_name]))
        self.store.watch(user.id, message.id, message.date.timestamp(), bool(message.out), kind, text, name)

    def _bots_own(self, message, text: str) -> bool:
        return bool(message.out and text and self.store.was_sent(text))  # ответ бота, а не человека: учиться нечему

    async def _on_message(self, event) -> None:
        if event.is_private:
            user = await event.get_chat()
            if self._follows(user):
                self.see(event.message, user)
                await self.look_at(event.message, user.id)

    async def look_at(self, message, chat_id: int) -> None:
        """Прочитать с фото номер заказа. Само фото и остальной текст с него не хранятся. Скачивание не отмечает сообщение прочитанным."""
        if message.out or not getattr(message, "photo", None):
            return
        async with self._eyes:  # по одному: распознавание занимает процессор
            try:
                picture = await self.client.download_media(message, bytes)
                note = await asyncio.to_thread(photos.look, picture) if picture else ""
            except Exception as problem:  # без фото бот работает как раньше
                log.warning("чат %s: фото не прочитать: %s", chat_id, type(problem).__name__)
                return
        if note:
            self.store.add_note(chat_id, message.id, note)

    async def catch_up(self) -> None:
        """Что написали, пока программа была выключена или без связи."""
        now = datetime.now(timezone.utc)
        edge = now - timedelta(hours=FIRST_HOURS)
        if seen := self.store.watched_newest():  # простояли дольше: с того места, где остановились
            edge = max(min(edge, datetime.fromtimestamp(seen, timezone.utc)), now - timedelta(days=MISSED_DAYS))
        for dialog in await self.client.get_dialogs(limit=200):
            if not dialog.is_user or not dialog.message or dialog.message.date < edge or not self._follows(dialog.entity):
                continue
            last = self.store.watched_last(dialog.id)
            if dialog.message.id <= last:
                continue
            messages = await self.client.get_messages(dialog.entity, limit=100, min_id=last)
            for message in reversed(messages):
                if message.date >= edge:
                    self.see(message, dialog.entity)
                    await self.look_at(message, dialog.id)

    # ── понимать ──
    def _finished(self) -> list[list]:
        """Законченные просьбы: подряд идущие сообщения человека."""
        done = []
        for chat_id, first in self.store.watched_new():
            part: list = []
            for row in self.store.watched_since(chat_id, first):
                if part and (row["ours"] or row["ts"] - part[-1]["ts"] > GAP):
                    done.append(part)
                    part = []
                if not row["ours"] and not row["thought"]:
                    part.append(row)
            if part and self.store.now() - part[-1]["ts"] > QUIET:
                done.append(part)
        return done

    async def think(self) -> int:
        """Что бот ответил бы сам. Ответ никуда не уходит, только в базу."""
        talks = self._finished()
        for rows in talks:
            chat_id = rows[0]["chat_id"]
            question = "\n".join(row["text"] for row in rows if row["text"] not in (HIDDEN, NO_TEXT))
            if not question.strip():
                self.store.thought(rows, "", PHOTO, "human", "", "", "текста нет")
                continue
            before = self.store.watched_history(chat_id, rows[0]["msg_id"], HISTORY)
            history = [("assistant" if row["ours"] else "user", row["text"]) for row in before]
            near = tuple(row["text"] or "" for row in before if rows[0]["ts"] - row["ts"] <= NEAR)
            day = tuple(row["text"] or "" for row in before if rows[0]["ts"] - row["ts"] <= DAY)
            person = Person(chat_id, rows[0]["name"] or "сотрудник", frozenset(RIGHTS))  # пишут сотрудники магазинов
            try:
                d = await self.bot.decide(question.replace(PHONE, " ").strip() or question, history, chat_id, person, near, day)
            except Exception as error:
                log.exception("чат %s: бот не смог подумать", chat_id)
                self.store.thought(rows, question, UNKNOWN, "human", "", "", f"сбой: {type(error).__name__}")
                continue
            kind = self._label(question, d)
            if kind == UNKNOWN and any(row["text"] == NO_TEXT or "[фото]" in (row["text"] or "") for row in rows):
                kind = ON_PHOTO
            self.store.thought(rows, question, kind, d.action, d.text, d.solution, d.reason)
        return len(talks)

    @staticmethod
    def _label(question: str, d) -> str:
        wish = find(question)
        if wish or d.reason.startswith("прос") and ": " in d.reason:
            return KINDS.get(wish.kind if wish else d.reason.split(": ")[-1], UNKNOWN)
        if d.action == "human":
            talk = d.reason == "бот не понял вопрос" and not find_orders(question) and not is_request(plain(question))
            return TALK if talk else UNKNOWN
        if d.topic == "заказы" and not is_request(plain(question)) and len([w for w in tokens(hide_orders(question)) if not w.isdigit()]) <= 3:
            return NUMBER
        return GREETING if d.topic in ("общее", "другое") else f"вопрос: {d.topic}"

    # ── рассказать ──
    def write_report(self) -> None:
        remember(self.store)
        for path, text in ((self.report, make_report(self.store)), (self.tasks, make_tasks(self.store))):
            fresh = path.with_suffix(".tmp")
            fresh.write_text(text, encoding="utf-8")
            fresh.replace(path)

    async def _every(self, seconds: float, work) -> None:
        while True:
            await asyncio.sleep(seconds)
            try:
                result = work()
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                log.exception("наблюдение: сбой, продолжаю")

    async def run(self) -> None:
        await asyncio.to_thread(self.bot.names.load)
        self.client.add_event_handler(self._on_message, events.NewMessage())
        await self.catch_up()
        relearn(self.store)
        await self.think()
        self.write_report()
        log.info("слежу молча: сообщений в базе %s, никому не пишу и ничего не отмечаю", self.store.watched_count())
        jobs = [asyncio.create_task(self._every(*job)) for job in
                ((THINK_EVERY, self.think), (REPORT_EVERY, self.write_report), (CATCH_UP_EVERY, self.catch_up))]
        try:
            await self.client.run_until_disconnected()
        finally:
            for job in jobs:
                job.cancel()


# ── отчёт ──
def _line(text: str, size: int = 160) -> str:
    text = " / ".join(part.strip() for part in text.splitlines() if part.strip()).replace("|", "¦")
    return text if len(text) <= size else text[:size - 1] + "…"


def make_report(store: Store) -> str:
    thoughts = store.thoughts()
    asks = [t for t in thoughts if t["kind"] not in (GREETING, TALK)]
    kinds: dict[str, list] = defaultdict(list)
    for t in asks:
        kinds[t["kind"]].append(t)
    replies = {t["id"]: store.human_answer(t["chat_id"], t["last_msg"], ANSWER_HOURS * 3600) for t in asks}

    out = ["# Что бот узнал, пока молча следит", "",
           f"Обновлено {clock.at(store.now()):%d.%m.%Y %H:%M}. Файл пишет сама программа, раз в 10 минут.",
           f"Сообщений: {store.watched_count()}, просьб: {len(asks)}, приветствий и разговоров: {len(thoughts) - len(asks)}.",
           "Бот никому не писал. «Бот сам» значит, что он ответил бы без человека.", ""]
    if not asks:
        return "\n".join(out + ["Просьб пока не было.", ""])

    out += ["## Что просят", "", "| Просьба | Сколько | Бот сам | Нашёл решение для человека | Человек отвечает, минут |", "|---|---|---|---|---|"]
    for kind, rows in sorted(kinds.items(), key=lambda pair: -len(pair[1])):
        waits = [replies[t["id"]][1] / 60 for t in rows if replies[t["id"]]]
        out.append(f"| {kind} | {len(rows)} | {sum(t['action'] == 'reply' for t in rows)} | "
                   f"{sum(t['action'] == 'human' and bool(t['solution']) for t in rows)} | {f'{median(waits):.0f}' if waits else 'нет ответа'} |")

    shops = Counter(t["name"] or str(t["chat_id"]) for t in asks)
    out += ["", "## Кто просит чаще", "", "| Чат | Просьб |", "|---|---|", *(f"| {_line(name, 60)} | {n} |" for name, n in shops.most_common(15))]

    def compare(title: str, rows: list, what) -> None:
        if rows:
            out.extend(["", f"## {title}", ""])
            for t in rows[-20:][::-1]:
                answer = replies[t["id"]]
                out.extend([f"- **{_line(t['question'])}**", f"  - бот: {_line(what(t))}",
                            f"  - человек: {_line(answer[0]) if answer else 'пока не ответил'}"])
    compare("Бот ответил бы так, а человек ответил так", [t for t in asks if t["action"] == "reply"], lambda t: t["reply"])
    compare("Бот нашёл решение, сделать должен человек", [t for t in asks if t["action"] == "human" and t["solution"]], lambda t: t["solution"])
    compare("Чего бот не понял", kinds.get(UNKNOWN, []), lambda t: t["reason"] or "не понял")

    words = Counter(latin(answer[0].splitlines()[0]).strip() for answer in replies.values() if answer)
    common = [(text, n) for text, n in words.most_common(15) if n > 1 and text]
    if common:
        out += ["", "## Что люди отвечают чаще всего", "", *(f"- «{_line(text, 80)}»: {n}" for text, n in common)]
    return "\n".join(out) + "\n"
