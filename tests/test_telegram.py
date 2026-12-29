"""Разбор событий Telegram без подключения к сети."""
import asyncio
import contextlib
import re
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from telethon import errors
from telethon.tl import types as tl
from telethon.tl.functions.messages import GetPeerDialogsRequest, MarkDialogUnreadRequest

from agent import session
from agent.config import Config, ConfigError
from agent.telegram import Telegram, WrongAccount, confirmed_phone, full_phone, kind_and_text, login

ME = 123456789
CLIENT = tl.User(id=7, first_name="Али")


def message(text="", media=None, out=False, id=1):
    return tl.Message(id=id, peer_id=tl.PeerUser(7), date=datetime.now(timezone.utc), message=text, media=media, out=out)


def contact(user_id, phone="+998901234567"):
    return tl.MessageMediaContact(phone, "A", "", "", user_id)


def test_phone_is_trusted_only_from_own_contact():
    assert confirmed_phone(message(media=contact(7)), CLIENT) == "901234567"
    assert confirmed_phone(message(media=contact(8)), CLIENT) == ""  # чужая карточка
    assert confirmed_phone(message(media=contact(0)), CLIENT) == ""
    assert confirmed_phone(message("мой номер +998901234567"), CLIENT) == ""  # номер текстом


def test_kinds():
    assert kind_and_text(message("привет")) == ("text", "привет")
    assert kind_and_text(message(media=tl.MessageMediaPhoto(photo=tl.Photo(1, 1, b"", None, [], 1)))) == ("media", "")
    link = tl.MessageMediaWebPage(tl.WebPageEmpty(1))
    assert kind_and_text(message("https://a.uz", media=link)) == ("text", "https://a.uz")


class Dialogs:
    def __init__(self):
        self.calls = []

    async def incoming(self, msg):
        self.calls.append(("in", msg.chat_id, msg.text))

    async def manual_reply(self, chat_id):
        self.calls.append(("manual", chat_id))

    async def work_message(self, text, reply_to):
        self.calls.append(("work", text))


def feed(msg, chat_id=7, sender=CLIENT, private=True, before=None):
    tg = Telegram(client=None, cfg=Config(tg_account_id=ME, work_chat=-100))
    tg.dialogs = Dialogs()
    if before:
        before(tg)

    async def get_sender():
        return sender

    async def go():
        await tg._on_message(SimpleNamespace(message=msg, chat_id=chat_id, is_private=private, get_sender=get_sender))
        await asyncio.gather(*tg._tasks)
    asyncio.run(go())
    return tg.dialogs.calls


def test_routing():
    assert feed(message("вопрос")) == [("in", 7, "вопрос")]
    assert feed(message("сам отвечу", out=True)) == [("manual", 7)]
    assert feed(message("+"), chat_id=-100, private=False) == [("work", "+")]
    assert feed(message("привет"), chat_id=-200, private=False) == []


def test_login_codes_bots_and_self_are_never_read():
    for sender in (tl.User(id=777000), tl.User(id=9, bot=True), tl.User(id=ME, is_self=True), tl.User(id=5, support=True)):
        assert feed(message("Login code: 12345"), sender=sender) == []


def test_own_sent_text_is_not_a_manual_reply():
    import time
    assert feed(message("ответ", out=True), before=lambda tg: tg._sent.append((7, "ответ", time.time()))) == []


def test_session_file_is_encrypted(tmp_path):
    path = tmp_path / "s.bin"
    session.save("секретная-строка", path)
    assert "секретная-строка".encode() not in path.read_bytes() and session.load(path) == "секретная-строка"
    assert session.load(tmp_path / "нет.bin") == ""


def test_unread_after_restart_nobody_is_skipped_silently(monkeypatch):
    import agent.telegram as module
    monkeypatch.setattr(module, "UNREAD_PAUSE", 0)
    monkeypatch.setattr(module, "UNREAD_CHATS", 3)

    def missed(started, chats):
        people = [tl.User(id=100 + n, first_name="A") for n in range(chats)]

        class Client:
            async def iter_dialogs(self, limit):
                for user in people:
                    yield SimpleNamespace(message=message("вопрос"), is_user=True, unread_count=1, entity=user)
        tg, posted = Telegram(Client(), Config(tg_account_id=ME, work_chat=-100)), []
        tg.dialogs, values = Dialogs(), {"started": started}
        tg.dialogs.store = SimpleNamespace(get=values.get, put=values.__setitem__)

        async def post_work(text, *_):
            posted.append(text)
        tg.post_work = post_work

        async def go():
            await tg._missed()
            await asyncio.gather(*tg._tasks)
        asyncio.run(go())
        return len(tg.dialogs.calls), posted
    assert missed("1", 2) == (2, [])
    count, posted = missed("1", 5)
    assert count == 3 and "Непрочитанных чатов 5" in posted[0]
    assert missed(None, 5) == (0, [])  # первый запуск: на старые сообщения не отвечаем


def test_phone_without_country_code():
    for text in ("90 123 45 67", "901234567", "+998 90 123-45-67", "998901234567", " (90) 123 45 67 "):
        assert full_phone(text) == "+998901234567", text
    assert full_phone("+7 999 123 45 67") == "+79991234567"
    assert full_phone("12345") == full_phone("") == full_phone("salom") == ""


class LoginClient:
    """Ведёт себя как Telegram при входе: на каждую попытку своя ошибка или успех."""

    def __init__(self, *results, user_id=ME):
        self.results, self.user_id, self.phones, self.logged_out, self.closed = list(results), user_id, [], False, False
        self.session = SimpleNamespace(save=lambda: "вход")

    async def start(self, phone, code_callback, password):
        self.phones.append(phone())
        result = self.results.pop(0)
        if result:
            raise result

    async def get_me(self):
        return tl.User(id=self.user_id, first_name="Demo")

    async def log_out(self):
        self.logged_out = True

    async def disconnect(self):
        self.closed = True


def sign_in(monkeypatch, client, *typed):
    import agent.telegram as module
    saved, answers = [], iter(typed)
    monkeypatch.setattr(module, "make_client", lambda cfg: client)
    monkeypatch.setattr(module.session, "save", saved.append)
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    try:
        return asyncio.run(login(Config(tg_account_id=ME))), saved
    finally:
        assert client.closed


def test_login_asks_again_after_a_wrong_number(monkeypatch):
    client = LoginClient(errors.PhoneNumberInvalidError(None), None)
    assert sign_in(monkeypatch, client, "ой", "90 000 00 00", "90 123 45 67") == ("Demo", ["вход"])
    assert client.phones == ["+998900000000", "+998901234567"]


def test_login_errors_are_plain_words(monkeypatch):
    for error, words in ((errors.ApiIdInvalidError(None), "TG_API_ID"), (errors.FloodWaitError(None, 120), "3 мин"),
                         (errors.PhoneNumberBannedError(None), "не пустил"), (RuntimeError("3 attempts"), "login.bat"),
                         (ConnectionError("x"), "интернет")):
        with pytest.raises(ConfigError, match=words):
            sign_in(monkeypatch, LoginClient(error), "901234567")
    with pytest.raises(ConfigError, match="три раза"):
        sign_in(monkeypatch, LoginClient(*[errors.PhoneNumberInvalidError(None)] * 3), *["901234567"] * 3)


def test_login_to_another_account_is_undone(monkeypatch):
    client = LoginClient(None, user_id=5)
    with pytest.raises(WrongAccount):
        sign_in(monkeypatch, client, "901234567")
    assert client.logged_out


# ── «прочитано» ставят только люди ──
class Account:
    """Чат с непрочитанным сообщением. clears: Telegram сам снимает отметку, когда мы отвечаем."""
    def __init__(self, unread=1, clears=True, broken=False):
        self.unread, self.clears, self.broken, self.mark, self.sent = unread, clears, broken, False, []

    @contextlib.asynccontextmanager
    async def action(self, *_):
        yield

    async def get_input_entity(self, chat_id):
        return tl.InputPeerUser(chat_id, 1)

    async def send_message(self, chat_id, text, link_preview):
        self.sent.append(text)
        if self.clears:
            self.unread = 0

    async def __call__(self, request):
        if self.broken:
            raise errors.RPCError(request, "FAIL", 400)
        if isinstance(request, GetPeerDialogsRequest):
            return SimpleNamespace(dialogs=[SimpleNamespace(unread_count=self.unread, unread_mark=self.mark)])
        assert isinstance(request, MarkDialogUnreadRequest)  # любой другой запрос, например «прочитано», это ошибка
        self.mark = bool(request.unread)


def answer(account, monkeypatch):
    async def at_once(_):
        pass
    monkeypatch.setattr("agent.telegram.asyncio.sleep", at_once)
    asyncio.run(Telegram(account, Config(tg_account_id=ME)).send(7, "ответ"))
    assert account.sent == ["ответ"]
    return account


def test_chat_stays_unread_after_the_answer(monkeypatch):
    assert answer(Account(clears=True), monkeypatch).mark
    kept = answer(Account(clears=False), monkeypatch)
    assert kept.unread == 1 and not kept.mark


def test_chat_read_by_people_stays_read(monkeypatch):
    assert not answer(Account(unread=0), monkeypatch).mark


def test_answer_is_sent_even_if_the_mark_fails(monkeypatch):
    answer(Account(broken=True), monkeypatch)


def test_program_never_marks_as_read():
    for file in (Path(__file__).parent.parent / "agent").glob("*.py"):
        assert not re.search(r"send_read_acknowledge|ReadHistory|ReadMention|mark_read", file.read_text(encoding="utf-8")), file.name
