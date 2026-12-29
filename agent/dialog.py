"""Что делать с сообщением: подождать, промолчать, предложить черновик, ответить, позвать сотрудника.

Про Telegram этот файл не знает: отправка и история приходят через transport, поэтому всё проверяется тестами.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Protocol

from .bot import Bot, Decision
from .config import Config
from .fixes import find
from .guard import hide_orders, mask
from .staff import Staff
from .store import Store
from .understand import KINDS
from .words import tokens

log = logging.getLogger(__name__)

HOUR, DAY = 3600, 86400

NOTICE = {
    "ru": "Здравствуйте! Отвечает автоматический помощник Demo. Если нужен сотрудник, напишите «оператор».",
    "uz_latn": "Assalomu alaykum! Sizga Demo avtomatik yordamchisi javob beryapti. Xodim kerak bo'lsa, «operator» deb yozing.",
    "uz_cyrl": "Ассалому алайкум! Сизга Demo автоматик ёрдамчиси жавоб беряпти. Ходим керак бўлса, «оператор» деб ёзинг.",
}
HANDOFF = {
    "ru": "Передал ваш вопрос человеку из поддержки, он ответит здесь.",
    "uz_latn": "Savolingizni yordam xizmati xodimiga yetkazdim, u shu yerda javob beradi.",
    "uz_cyrl": "Саволингизни ёрдам хизмати ходимига етказдим, у шу ерда жавоб беради.",
}
HELP = ("Ответьте на это сообщение: «+» отправить, «+ ваш текст» отправить свой, «-» не отправлять, "
        "«= склад» научить, что это вопрос про склад")


@dataclass(frozen=True)
class Incoming:
    chat_id: int
    msg_id: int
    name: str = ""
    text: str = ""
    kind: str = "text"  # text, contact, media (голос, видео, файл, фото без подписи), skip (стикер)
    phone: str = ""  # только номер, который подтвердил сам Telegram


class Transport(Protocol):
    async def history(self, chat_id: int) -> list[tuple[str, str]]: ...
    async def send(self, chat_id: int, text: str) -> None: ...
    async def post_work(self, text: str, chat_id: int | None = None, name: str = "") -> int: ...


class Dialogs:
    def __init__(self, cfg: Config, store: Store, bot: Bot, transport: Transport, staff: Staff,
                 sleep=asyncio.sleep):
        self.cfg, self.store, self.bot, self.tg, self._sleep = cfg, store, bot, transport, sleep
        self.staff = staff
        self._waiting: dict[int, list[Incoming]] = {}
        self._version: dict[int, int] = {}  # растёт с каждым новым сообщением и ручным ответом в чате

    # ── входящее от собеседника ──
    async def incoming(self, msg: Incoming) -> None:
        chat = self.store.chat(msg.chat_id)
        if msg.msg_id <= chat["last_msg"] or msg.chat_id in self.cfg.exclude_ids:
            return
        if msg.phone and msg.phone != chat["phone"]:
            # Сменился номер: прежнее подтверждение заказа больше не действует.
            self.store.update_chat(msg.chat_id, phone=msg.phone, client_key=None)
        if msg.kind == "skip" or self.stopped():
            return
        self._waiting.setdefault(msg.chat_id, []).append(msg)
        version = self._bump(msg.chat_id)
        # Просьбу шлют кусками: привет, номер, что сделать. На одном приветствии или номере ждём дольше.
        short = len(tokens(hide_orders(" ".join(m.text for m in self._waiting[msg.chat_id])))) <= 3
        await self._sleep(self.cfg.wait_seconds * (2 if short else 1))
        if self._version[msg.chat_id] != version:
            return  # человек дописал ещё: ответит обработчик последнего сообщения
        try:
            await self._handle(msg.chat_id, version)
        except Exception:
            log.exception("чат %s: сбой", msg.chat_id)
            await self._call_human(msg.chat_id, msg.name, "", "сбой программы, подробности в logs/agent.log")
            self._done(msg.chat_id)

    def _bump(self, chat_id: int) -> int:
        self._version[chat_id] = self._version.get(chat_id, 0) + 1
        return self._version[chat_id]

    def _done(self, chat_id: int) -> None:
        batch = self._waiting.pop(chat_id, [])
        if batch:
            self.store.update_chat(chat_id, last_msg=max(m.msg_id for m in batch))

    def stopped(self) -> bool:
        return self.store.get("stopped") == "1"

    def _silent_now(self, chat_id: int) -> bool:
        return self.stopped() or self.store.chat(chat_id)["paused_until"] > self.store.now()

    async def _handle(self, chat_id: int, version: int) -> None:
        batch = list(self._waiting.get(chat_id, ()))
        if not batch:
            return
        name = batch[-1].name
        question = "\n".join(m.text for m in batch if m.text)
        if self._silent_now(chat_id):
            self._done(chat_id)
            return
        self.store.expire_drafts(chat_id, "устарел")  # человек написал новое, старый черновик не по теме

        person = self.staff.get(chat_id)
        daily = self.cfg.max_per_staff_day if person else self.cfg.max_per_chat_day
        if self.store.count("handled", DAY, chat_id) >= daily \
                or self.store.count("handled", HOUR) >= self.cfg.max_per_hour:
            if not self.store.count("limit", DAY, chat_id):
                self.store.add_event(chat_id, "limit")
                await self._call_human(chat_id, name, question, "превышен лимит ответов, дальше отвечает сотрудник")
            self._done(chat_id)
            return
        self.store.add_event(chat_id, "handled")

        media = any(m.kind == "media" for m in batch) or "[фото]" in question
        if any(m.kind == "media" for m in batch) and not (question and find(question)):
            await self._call_human(chat_id, name, question, "прислали голосовое, фото или файл")
            self._done(chat_id)
            return

        decision = await self.bot.decide(question, await self.tg.history(chat_id), chat_id, person)
        if media and decision.action == "human":
            decision.reason += "; есть фото или файл, бот их не видит"
        if self._version[chat_id] != version or self._silent_now(chat_id):
            log.info("чат %s: пока бот искал ответ, появилось новое сообщение, ответ отброшен", chat_id)
            return
        await self._act(chat_id, name, question, decision)
        self._done(chat_id)

    async def _act(self, chat_id: int, name: str, question: str, d: Decision) -> None:
        self.store.log(chat_id, d.action, mask(question), d.text, d.topic, d.reason)
        if d.action == "silent":
            return
        if d.action == "human":
            if question:
                self.bot.knowledge.unanswered(mask(question), d.reason)
            await self._call_human(chat_id, name, question, d.reason, d.text, d.topic, d.language, d.solution)
            return
        text = d.text
        if not self.store.chat(chat_id)["noticed"]:
            text = f"{NOTICE[d.language]}\n\n{text}"
        if d.topic in self.cfg.auto_topics:
            await self._send(chat_id, text, "ответил бот")
            return
        await self._post_draft("📝 Черновик", chat_id, name, question, text, d.topic)

    async def _post_draft(self, title, chat_id, name, question, reply, topic="", reason="", solution="") -> None:
        draft = self.store.add_draft(chat_id, question, reply, topic)
        parts = [f"{title} №{draft}" + (f" · {topic}" if topic else "")]
        if self.staff.get(chat_id) is None:
            parts.append(f"👤 Нет в списке сотрудников, ID {chat_id}\n"
                         f"Дать доступ: строка в сотрудники.txt: {chat_id}; {name or 'Имя'}; заказы, склад")
        if reason:
            parts.append(f"Причина: {reason}")
        if question:
            parts.append(f"❓ {question}")
        if solution:
            parts.append(f"🔧 По 1С: {solution}")
        if reply:
            parts.append(f"💬 {reply}")
        parts.append(HELP)
        self.store.set_draft(draft, work_msg=await self.tg.post_work("\n\n".join(parts), chat_id, name))

    async def _call_human(self, chat_id, name, question, reason, reply="", topic="", language="", solution="") -> None:
        await self._post_draft("🙋 Нужен человек", chat_id, name, question, reply, topic, reason, solution)
        # Клиенту пишем сами, только если автоответы вообще включены, и не чаще раза в 12 часов.
        if self.cfg.auto_topics and language and not self.store.count("handoff", 12 * HOUR, chat_id):
            self.store.add_event(chat_id, "handoff")
            await self._send(chat_id, HANDOFF[language], "передано сотруднику", notice=False)

    async def _send(self, chat_id: int, text: str, event: str, notice: bool = True) -> None:
        await self.tg.send(chat_id, text)
        if notice:
            self.store.update_chat(chat_id, noticed=1)
        self.store.add_event(chat_id, "sent")
        self.store.log(chat_id, event, reply=text)

    # ── сотрудник написал клиенту руками ──
    async def manual_reply(self, chat_id: int) -> None:
        self._bump(chat_id)
        self._done(chat_id)
        self.store.expire_drafts(chat_id, "ответил сотрудник")
        hours = self.cfg.staff_pause_hours if self.staff.get(chat_id) else self.cfg.human_pause_hours
        self.store.update_chat(chat_id, paused_until=self.store.now() + hours * HOUR)

    # ── команды и решения в рабочем чате ──
    async def work_message(self, text: str, reply_to: int | None = None) -> None:
        text = text.strip()
        command = text.lower()
        if reply_to is None:
            if command == "стоп":
                self.store.put("stopped", "1")
                await self.tg.post_work("⛔️ Бот остановлен во всех чатах. Включить: старт")
            elif command == "старт":
                self.store.put("stopped", "")
                await self.tg.post_work("✅ Бот работает. " + self._mode())
            elif command == "статус":
                await self.tg.post_work(self._status())
            return

        draft = self.store.draft_by_message(reply_to)
        if draft is None:
            return
        if draft["status"] != "ждёт":
            await self.tg.post_work(f"Черновик №{draft['id']} уже закрыт: {draft['status']}.")
            return
        if command.startswith("="):
            await self._teach(draft, command[1:].strip())
            return
        if command == "-":
            self.store.set_draft(draft["id"], status="отклонён")
            return
        if not text.startswith("+"):
            return  # обычное обсуждение в группе, клиенту не уходит
        own = text[1:].strip()
        reply = own or draft["reply"]
        if not reply:
            await self.tg.post_work(f"В №{draft['id']} нет готового ответа. Напишите: + ваш текст")
            return
        # Сначала закрываем черновик: два «+» подряд не должны отправить ответ дважды.
        self.store.set_draft(draft["id"], status="отправлен")
        try:
            await self._send(draft["chat_id"], reply, "текст сотрудника" if own else "черновик одобрен", notice=not own)
        except Exception as error:
            log.exception("черновик %s не ушёл", draft["id"])
            self.store.set_draft(draft["id"], status="ждёт")
            await self.tg.post_work(f"❌ №{draft['id']} не отправлен: {type(error).__name__}")
            return
        if own and draft["question"]:
            self.bot.knowledge.suggest(mask(draft["question"]), mask(own))
        await self.tg.post_work(f"✅ №{draft['id']} отправлен")

    async def _teach(self, draft, kind: str) -> None:
        """«= склад»: запомнить пример и сразу ответить заново."""
        phrase = self.bot.teach(draft["question"], kind) if kind in KINDS else ""
        if not phrase:
            await self.tg.post_work("Не записал. Темы: " + ", ".join(KINDS) if kind not in KINDS
                                    else "Не записал: в сообщении нет понятных слов.")
            return
        self.store.set_draft(draft["id"], status="бот научен")
        await self.tg.post_work(f"🎓 Запомнил: «{phrase}» это {kind}")
        chat_id = draft["chat_id"]
        decision = await self.bot.decide(draft["question"], [], chat_id, self.staff.get(chat_id))
        await self._act(chat_id, "", draft["question"], decision)

    def _mode(self) -> str:
        topics = ", ".join(sorted(self.cfg.auto_topics))
        return f"Сам отвечает на темы: {topics}." if topics else "Режим: только черновики."

    def _status(self) -> str:
        knowledge, counts = self.bot.knowledge, self.bot.names.counts()
        return "\n".join([
            "⛔️ Остановлен" if self.stopped() else "✅ Работает",
            self._mode(),
            f"За сутки: обработано {self.store.count('handled', DAY)}, отправлено {self.store.count('sent', DAY)}",
            f"Ждут решения: {self.store.waiting_drafts()}",
            f"Сотрудников в списке: {len(self.staff.people())}"
            + (f", строк с ошибкой: {len(self.staff.errors)}" if self.staff.errors else ""),
            f"Выучено из 1С: продавцов {counts['sellers']}, товаров {counts['products']}",
            f"Ответов в знаниях: {knowledge.ready}, без ответа: {knowledge.empty}",
        ])
