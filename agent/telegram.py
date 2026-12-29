"""Аккаунт Telegram через Telethon: принять личные сообщения, показать черновики, отправить ответ."""
from __future__ import annotations

import asyncio
import getpass
import logging
import re
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from html import escape

from telethon import TelegramClient, errors, events
from telethon.sessions import StringSession
from telethon.tl.functions.messages import GetPeerDialogsRequest, MarkDialogUnreadRequest
from telethon.tl.types import InputDialogPeer, MessageMediaContact, MessageMediaWebPage, User

from . import session
from .config import Config, ConfigError
from .dialog import Dialogs, Incoming
from .onec import phone_key
from .watch import QuietClient

log = logging.getLogger(__name__)

TELEGRAM_SERVICE = 777000  # отсюда приходят коды входа: никогда не читаем и не отвечаем
HISTORY = 20
UNREAD_HOURS, UNREAD_CHATS, UNREAD_PAUSE = 12, 40, 5  # часов, чатов, секунд между чатами


class WrongAccount(Exception):
    pass


def make_client(cfg: Config, quiet: bool = False) -> TelegramClient:
    if not (cfg.tg_api_id and cfg.tg_api_hash):
        raise ConfigError("Впишите TG_API_ID и TG_API_HASH в .env (их выдаёт https://my.telegram.org)")
    if not cfg.tg_account_id:
        raise ConfigError("Впишите TG_ACCOUNT_ID в .env")
    client = (QuietClient if quiet else TelegramClient)(StringSession(session.load()), cfg.tg_api_id, cfg.tg_api_hash, flood_sleep_threshold=60)
    client.parse_mode = None  # ответы уходят как обычный текст
    return client


def _check_account(me: User, cfg: Config) -> None:
    if me.id != cfg.tg_account_id:
        raise WrongAccount(f"Вошли в аккаунт {me.id}, а в .env указан {cfg.tg_account_id}")


def full_phone(text: str) -> str:
    """Номер с кодом страны: «90 123 45 67» это +998901234567. Пусто, если это не номер."""
    digits = re.sub(r"\D", "", text)
    if len(digits) == 9 and not text.strip().startswith("+"):
        digits = "998" + digits
    return "+" + digits if 10 <= len(digits) <= 15 else ""


def _ask_phone() -> str:
    while True:
        phone = full_phone(input("Телефон аккаунта (+998...): "))
        if phone:
            print("Вхожу по номеру", phone)
            return phone
        print("Это не похоже на номер. Введите полностью, например +998901234567")


async def _sign_in(client) -> None:
    for _ in range(3):
        try:
            await client.start(
                phone=_ask_phone,
                code_callback=lambda: re.sub(r"\D", "", input("Код из Telegram: ")),
                password=lambda: getpass.getpass("Облачный пароль (не виден при вводе): "),
            )
            return
        except errors.PhoneNumberInvalidError:
            print("Telegram не знает такой номер. Проверьте его и введите ещё раз.")
    raise ConfigError("Номер три раза не подошёл. Проверьте его в Telegram: «Настройки», «Мой аккаунт»")


async def login(cfg: Config) -> str:
    """Вход в окне программы: телефон, код и пароль вводит сам владелец аккаунта."""
    client = make_client(cfg)
    try:
        await _sign_in(client)
        me = await client.get_me()
        try:
            _check_account(me, cfg)
        except WrongAccount:
            await client.log_out()  # чужой аккаунт: не оставляем в нём открытый вход
            raise
        session.save(client.session.save())
        return me.first_name or str(me.id)
    except errors.ApiIdInvalidError:
        raise ConfigError("Telegram не принял ключи: проверьте TG_API_ID и TG_API_HASH в .env") from None
    except errors.FloodWaitError as error:
        raise ConfigError(f"Слишком много попыток входа. Подождите {error.seconds // 60 + 1} мин и запустите login.bat снова") from None
    except errors.RPCError as error:
        raise ConfigError(f"Telegram не пустил: {error}") from None
    except RuntimeError:
        raise ConfigError("Код или пароль три раза не подошёл. Запустите login.bat ещё раз") from None
    except (OSError, asyncio.TimeoutError):
        raise ConfigError("Нет связи с Telegram: проверьте интернет") from None
    finally:
        await client.disconnect()


async def connect(cfg: Config) -> TelegramClient:
    client = make_client(cfg, quiet=cfg.only_watch)
    await client.connect()
    if not await client.is_user_authorized():
        await client.disconnect()
        raise ConfigError("Нет входа в Telegram: запустите login.bat")
    _check_account(await client.get_me(), cfg)
    return client


def kind_and_text(message) -> tuple[str, str]:
    text = message.message or ""
    if isinstance(message.media, MessageMediaContact):
        return "contact", "[прислал контакт]"
    if message.sticker or message.action:
        return "skip", ""
    if message.media and not isinstance(message.media, MessageMediaWebPage):
        return ("text", f"[фото] {text}") if message.photo and text else ("media", text)
    return ("text", text) if text else ("skip", "")


def confirmed_phone(message, sender: User) -> str:
    """Номер, которому можно верить: его показывает сам Telegram, а не текст сообщения."""
    media = message.media
    if isinstance(media, MessageMediaContact) and media.user_id and media.user_id == sender.id:
        return phone_key(media.phone_number)
    return phone_key(sender.phone or "")


class Telegram:
    def __init__(self, client: TelegramClient, cfg: Config) -> None:
        self.client, self.cfg = client, cfg
        self.work = cfg.work_chat or cfg.tg_account_id
        self._sent: deque[tuple[int, str, float]] = deque(maxlen=200)  # чат, текст, когда: наши отправки
        self._posted: set[int] = set()
        self._tasks: set[asyncio.Task] = set()
        self.dialogs: Dialogs | None = None

    # ── то, что нужно Dialogs ──
    async def history(self, chat_id: int) -> list[tuple[str, str]]:
        messages = await self.client.get_messages(chat_id, limit=HISTORY)
        result = []
        for message in reversed(messages):
            kind, text = kind_and_text(message)
            if kind == "media":
                text = f"[файл или голосовое] {text}".strip()
            if text:
                result.append(("assistant" if message.out else "user", text))
        return result

    async def _unread(self, chat_id: int) -> bool:
        peer = InputDialogPeer(await self.client.get_input_entity(chat_id))
        dialog = (await self.client(GetPeerDialogsRequest([peer]))).dialogs[0]
        return bool(dialog.unread_count or dialog.unread_mark)

    async def _keep_unread(self, chat_id: int) -> None:
        """В аккаунте работают люди: если Telegram снял «непрочитано» из-за ответа бота, вернуть."""
        try:
            if not await self._unread(chat_id):
                peer = InputDialogPeer(await self.client.get_input_entity(chat_id))
                await self.client(MarkDialogUnreadRequest(peer, unread=True))
        except Exception as error:  # ответ уже ушёл, из-за отметки его терять нельзя
            log.warning("чат %s: не вернул отметку «непрочитано»: %s", chat_id, error)

    async def send(self, chat_id: int, text: str) -> None:
        """Отправить ответ. «Прочитано» бот не ставит никогда: что прочитано, решают люди."""
        try:
            unread = await self._unread(chat_id)
        except Exception as error:
            log.warning("чат %s: не узнал, прочитан ли он: %s", chat_id, error)
            unread = True
        async with self.client.action(chat_id, "typing"):
            await asyncio.sleep(min(1 + len(text) / 40, 7))
        self._sent.append((chat_id, text, time.time()))
        await self.client.send_message(chat_id, text, link_preview=False)
        if unread:
            await self._keep_unread(chat_id)

    async def post_work(self, text: str, chat_id: int | None = None, name: str = "") -> int:
        body = escape(text[:3500])
        if chat_id is not None:
            head, _, rest = body.partition("\n")
            body = f'{head} · <a href="tg://user?id={chat_id}">{escape(name or str(chat_id))}</a>\n{rest}'
        target = self.cfg.work_chat or "me"
        message = await self.client.send_message(target, body, parse_mode="html", link_preview=False)
        self._posted.add(message.id)
        return message.id

    # ── события ──
    def _is_ours(self, chat_id: int, text: str) -> bool:
        return any(c == chat_id and t == text and time.time() - at < 120 for c, t, at in self._sent)

    def _accepts(self, sender) -> bool:
        return isinstance(sender, User) and not (
            sender.bot or sender.is_self or sender.support or sender.deleted
            or sender.id in (TELEGRAM_SERVICE, self.cfg.tg_account_id))

    async def _incoming(self, message, sender) -> None:
        if not self._accepts(sender):
            return
        kind, text = kind_and_text(message)
        phone = confirmed_phone(message, sender)
        if kind == "contact":
            own = bool(message.media.user_id) and message.media.user_id == sender.id
            text = "[прислал свой контакт, телефон подтверждён]" if own else "[прислал чужой контакт]"
        name = " ".join(filter(None, [sender.first_name, sender.last_name]))
        await self.dialogs.incoming(Incoming(sender.id, message.id, name, text, kind, phone))

    def _start(self, work) -> None:
        # Обработка ждёт и думает секундами: отдельной задачей, чтобы не держать очередь Telegram.
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._finished)

    def _finished(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception():
            log.error("сбой обработчика", exc_info=task.exception())

    async def _on_message(self, event) -> None:
        message = event.message
        if event.chat_id == self.work:
            if message.id not in self._posted and message.message:
                self._start(self.dialogs.work_message(message.message, message.reply_to_msg_id))
            return
        if not event.is_private:
            return
        if message.out:
            if not self._is_ours(event.chat_id, message.message or ""):
                await self.dialogs.manual_reply(event.chat_id)
            return
        self._start(self._incoming(message, await event.get_sender()))

    async def _missed(self) -> None:
        """Непрочитанное за последние часы, пока программа была выключена."""
        edge = datetime.now(timezone.utc) - timedelta(hours=UNREAD_HOURS)
        first_run = not self.dialogs.store.get("started")
        self.dialogs.store.put("started", "1")
        missed = []
        # Список чатов нужен и для того, чтобы Telethon узнал рабочую группу и собеседников.
        async for dialog in self.client.iter_dialogs(limit=200):
            message = dialog.message
            if first_run or not dialog.is_user or not dialog.unread_count:
                continue
            if message and not message.out and message.date > edge and self._accepts(dialog.entity):
                missed.append((message, dialog.entity))
        if len(missed) > UNREAD_CHATS:
            await self.post_work(f"⚠️ Непрочитанных чатов {len(missed)}. Отвечу в {UNREAD_CHATS} последних, остальные посмотрите сами.")
        if missed:
            self._start(self._catch_up(missed[:UNREAD_CHATS]))

    async def _catch_up(self, missed) -> None:
        for message, sender in missed:  # с паузой: пачка ответов разом похожа на рассылку
            await self._incoming(message, sender)
            await asyncio.sleep(UNREAD_PAUSE)

    async def run(self, dialogs: Dialogs) -> None:
        self.dialogs = dialogs
        await asyncio.to_thread(dialogs.bot.names.load)  # имена продавцов и товаров до первого вопроса
        await self._missed()
        self.client.add_event_handler(self._on_message, events.NewMessage())
        await self.post_work("🤖 Бот запущен.\n" + dialogs._status() + "\nКоманды: стоп, старт, статус")
        log.info("запущен")
        await self.client.run_until_disconnected()
