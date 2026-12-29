"""Режим «следить»: молчит при любых условиях и записывает, что узнал."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl import types as tl
from telethon.tl.functions import account, messages

from agent.bot import Bot
from agent.config import KNOWLEDGE, Config, ConfigError, load
from agent.knowledge import Knowledge
from agent.onec_staff import StaffDemo
from agent.store import Store
from agent.telegram import Telegram, kind_and_text, make_client
from agent.watch import GREETING, HIDDEN, PHOTO, UNKNOWN, Forbidden, QuietClient, Watcher, hide

ME = 123456789
SHOP = tl.User(id=7, first_name="Demo", last_name="Chilonzor")
PEER = tl.InputPeerUser(7, 1)
NOW = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)


@pytest.fixture
def quiet(monkeypatch):
    passed = []

    async def network(self, sender, request, *args, **kwargs):
        passed.append(type(request).__name__)
    monkeypatch.setattr(TelegramClient, "_call", network)

    def run(work):
        async def go():
            client = QuietClient(StringSession(), 1, "x")
            return await work(client)
        return asyncio.run(go())
    return run, passed


@pytest.mark.parametrize("work", [
    lambda c: c.send_message(PEER, "ответ"),
    lambda c: c.send_read_acknowledge(PEER),
    lambda c: c.edit_message(PEER, 1, "другое"),
    lambda c: c.delete_messages(PEER, [1]),
    lambda c: c(messages.SetTypingRequest(PEER, tl.SendMessageTypingAction())),
    lambda c: c(messages.MarkDialogUnreadRequest(tl.InputDialogPeer(PEER), unread=True)),
    lambda c: c(messages.ReadHistoryRequest(PEER, 5)),
    lambda c: c(account.UpdateStatusRequest(offline=False)),
    lambda c: c([messages.GetDialogFiltersRequest(), messages.ReadHistoryRequest(PEER, 5)]),
])
def test_nothing_can_be_sent_or_marked(quiet, work):
    run, passed = quiet
    with pytest.raises(Forbidden):
        run(work)
    assert passed == []


def test_reading_is_allowed(quiet):
    run, passed = quiet
    run(lambda c: c(messages.GetHistoryRequest(PEER, 0, None, 0, 1, 0, 0, 0)))
    assert passed == ["GetHistoryRequest"]


def test_silent_unless_answering_is_switched_on():
    assert load({}).only_watch and load({"MODE": "следить"}).only_watch and Config().only_watch
    assert not load({"MODE": " Отвечать "}).only_watch
    with pytest.raises(ConfigError):
        load({"MODE": "да"})


def test_quiet_connection_is_used(monkeypatch):
    monkeypatch.setattr("agent.telegram.session.load", lambda: "")

    async def kinds():
        cfg = Config(tg_api_id=1, tg_api_hash="x", tg_account_id=ME)
        return type(make_client(cfg, quiet=True)), type(make_client(cfg))
    assert asyncio.run(kinds()) == (QuietClient, TelegramClient)


class Chat:
    """Наблюдатель без сети. У client нет ни одного метода: любое обращение к Telegram уронит тест."""

    def __init__(self, tmp_path, **cfg):
        self.now, self.id = NOW, 0
        self.store = Store(":memory:", lambda: self.now.timestamp())
        cfg = Config(tg_account_id=ME, **cfg)
        bot = Bot(StaffDemo(), Store(":memory:"), Knowledge(KNOWLEDGE), today=lambda: NOW.date())
        self.watcher = Watcher(object(), cfg, self.store, bot, Telegram(None, cfg)._accepts, kind_and_text, tmp_path / "отчёт.md")

    def say(self, text, out=False, wait=5, user=SHOP, media=None):
        self.now += timedelta(seconds=wait)
        self.id += 1
        message = tl.Message(id=self.id, peer_id=tl.PeerUser(user.id), date=self.now, message=text, out=out, media=media)

        async def chat():
            return user
        asyncio.run(self.watcher._on_message(SimpleNamespace(is_private=True, message=message, get_chat=chat)))

    def think(self, wait=60):
        self.now += timedelta(seconds=wait)
        asyncio.run(self.watcher.think())
        return self.store.thoughts()

    def report(self):
        self.watcher.write_report()
        return self.watcher.report.read_text(encoding="utf-8")


def test_parts_of_one_request_are_joined_and_compared_with_the_human(tmp_path):
    chat = Chat(tmp_path)
    chat.say("assalomu alaykum")
    chat.say("ON-26/00001")
    chat.say("sotuvchini Shahzod Yusupovga ozgartirib bering", wait=30)
    assert chat.think(wait=10) == []  # человек может дописать
    chat.say("Boldi", out=True, wait=300)
    (one,) = chat.think()
    assert one["kind"] == "сменить продавца" and "Каримов Акмал → Shahzod Yusupov" in one["solution"]
    text = chat.report()
    assert "| сменить продавца | 1 | 0 | 1 | 5 |" in text and "человек: Boldi" in text and "Demo Chilonzor" in text
    assert chat.think() == [one]  # второй раз об одном и том же не думает


def test_pause_starts_a_new_request(tmp_path):
    chat = Chat(tmp_path)
    chat.say("ON-26/00001 500 000 tolov korinmayapti")
    chat.say("ON-26/00001 yopip bering", wait=600)
    chat.say("printer ishlamayapti yordam bering", wait=600)
    chat.say("salom", wait=600)
    chat.say("", media=tl.MessageMediaPhoto(photo=tl.Photo(1, 1, b"", None, [], 1)), wait=600)
    assert [t["kind"] for t in chat.think()] == ["оплата не видна", "закрыть договор", "программа или техника не работает", GREETING, PHOTO]
    text = chat.report()
    assert "просьб: 4, приветствий и разговоров: 1" in text and "нет ответа" in text


def test_passwords_never_reach_the_disk(tmp_path):
    chat = Chat(tmp_path)
    for text in ("login: shop1 parol: Qwerty77", "пароль такой", "Zx9912!", "karta 8600 1234 5678 9012", "+998 90 123 45 67"):
        chat.say(text)
    kept = " ".join(row["text"] for row in chat.store.watched_history(7, 99, 50))
    for secret in ("Qwerty77", "Zx9912", "9012", "123 45 67"):
        assert secret not in kept
    assert hide("ON-26/00001 350000000000001 2 644 000") == "ON-26/00001 350000000000001 2 644 000"
    assert hide("да, спасибо", HIDDEN) == "да, спасибо"


def test_who_is_not_followed(tmp_path):
    chat = Chat(tmp_path, exclude_ids=frozenset({8}))
    for user in (tl.User(id=777000), tl.User(id=8, first_name="A"), tl.User(id=9, bot=True), tl.User(id=ME, is_self=True)):
        chat.say("Login code: 12345", user=user)
    chat.store.log(7, "ответил бот", reply="Ответ бота")
    chat.say("Ответ бота", out=True)
    assert chat.store.watched_count() == 0


def test_bot_failure_does_not_stop_watching(tmp_path, monkeypatch):
    chat = Chat(tmp_path)

    async def broken(*_):
        raise KeyError("сбой")
    monkeypatch.setattr(chat.watcher.bot, "decide", broken)
    chat.say("ON-26/00001 nima boldi")
    (one,) = chat.think()
    assert one["kind"] == UNKNOWN and "сбой" in one["reason"]


def test_catches_up_after_a_break(tmp_path):
    chat = Chat(tmp_path)
    now = datetime.now(timezone.utc)
    sent = [tl.Message(id=n, peer_id=tl.PeerUser(7), date=now - timedelta(hours=age), message=f"xabar {n}", out=False)
            for n, age in ((1, 30), (2, 2), (3, 1))]

    class Client:
        asked = []

        async def get_dialogs(self, limit):
            return [SimpleNamespace(id=7, is_user=True, message=sent[-1], entity=SHOP)]

        async def get_messages(self, entity, limit, min_id):
            self.asked.append(min_id)
            return [m for m in reversed(sent) if m.id > min_id]
    chat.watcher.client = Client()
    asyncio.run(chat.watcher.catch_up())
    asyncio.run(chat.watcher.catch_up())
    assert chat.store.watched_count() == 2 and Client.asked == [0]  # старое не берёт, второй раз не читает


def test_long_break_is_read_from_where_it_stopped(tmp_path):
    chat = Chat(tmp_path)
    now = datetime.now(timezone.utc)
    chat.store.watch(7, 1, (now - timedelta(hours=50)).timestamp(), False, "text", "до остановки", "Demo")
    sent = [tl.Message(id=n, peer_id=tl.PeerUser(7), date=now - timedelta(hours=age), message=f"xabar {n}", out=False) for n, age in ((2, 40), (3, 30))]

    class Client:
        async def get_dialogs(self, limit):
            return [SimpleNamespace(id=7, is_user=True, message=sent[-1], entity=SHOP)]

        async def get_messages(self, entity, limit, min_id):
            return sent[::-1]
    chat.watcher.client = Client()
    asyncio.run(chat.watcher.catch_up())
    assert chat.store.watched_count() == 3


# ── память задач ──
def tasks_of(chat):
    chat.report()
    return chat.store.tasks(), chat.watcher.tasks.read_text(encoding="utf-8")


def test_tasks_are_remembered_with_the_outcome(tmp_path):
    chat = Chat(tmp_path)
    chat.say("ON-26/00001 sotuvchini Shahzod Yusupovga ozgartirib bering")
    chat.say("hozir", out=True, wait=200)
    chat.say("rahmat", wait=300)
    chat.say("ON-26/00002 yopip bering", wait=600)
    chat.say("salom", wait=600)
    chat.think()
    (seller, close), text = tasks_of(chat)
    assert (seller["kind"], seller["orders"], seller["status"], seller["answer"]) == ("сменить продавца", "ON-26/00001", "ответили", "hozir")
    assert close["status"] == "ждёт" and "Ждут: 1, ответили: 1, сделано: 0" in text and "выключить EPOS" in text
    chat.say("Boldi ✅", out=True, wait=60)
    assert [t["status"] for t in tasks_of(chat)[0]] == ["ответили", "сделано"]  # ответ относится к последней просьбе


def test_bots_own_answer_closes_the_task(tmp_path):
    chat = Chat(tmp_path)
    chat.say("ON-26/00001 sotuvchini Shahzod Yusupovga ozgartirib bering")
    chat.think()
    chat.store.log(7, "ответил бот", reply="Тайёр ✅ ON-26/00001")
    (task,), _ = tasks_of(chat)
    assert task["status"] == "сделано" and task["answer"].startswith("бот: Тайёр")


def test_tasks_outlive_the_chat_history(tmp_path):
    chat = Chat(tmp_path)
    chat.say("ON-26/00001 yopip bering")
    chat.think()
    tasks_of(chat)
    chat.now += timedelta(days=400)
    chat.store.purge(90)
    (task,), text = tasks_of(chat)
    assert chat.store.watched_count() == 0 and not chat.store.thoughts() and "yopip bering" in task["question"] and "закрыть договор" in text


def test_ordinary_talk_is_not_a_task(tmp_path):
    chat = Chat(tmp_path)
    for text in ("salom", "yoo", "xm mayli", "kursi necha bugun"):
        chat.say(text, wait=600)
    chat.think()
    assert tasks_of(chat)[0] == []


def test_what_was_not_understood_is_thought_over_again(tmp_path):
    from agent.tasks import relearn
    chat = Chat(tmp_path)
    chat.say("salom", wait=5)
    chat.think()
    chat.say("ON-26/00001", wait=600)
    chat.say("sotuvchini Shahzod Yusupovga ozgartirib bering")
    (_, late) = chat.think()
    chat.store.db.execute("UPDATE thoughts SET kind=?, solution='' WHERE id=?", (UNKNOWN, late["id"]))  # так было до обучения
    tasks_of(chat)
    assert relearn(chat.store) == 1 and [t["kind"] for t in chat.think()] == [GREETING, "сменить продавца"]
    (task,), _ = tasks_of(chat)
    assert task["kind"] == "сменить продавца" and "Shahzod Yusupov" in task["solution"] and relearn(chat.store) == 0


@pytest.mark.parametrize("text", ["манга откизиб берила", "manga otkazib bering", "менга ўтказиб беринг", "manga o'tqazib bervoring", "манга утказиб беринг"])
def test_transfer_to_me_means_the_one_who_writes(tmp_path, text):
    chat = Chat(tmp_path)
    chat.say("ON-26/00001", user=tl.User(id=9, first_name="Demo_Shahzod"))
    chat.say(text, user=tl.User(id=9, first_name="Demo_Shahzod"))
    (one,) = chat.think()
    assert one["kind"] == "сменить продавца" and "Каримов Акмал → Shahzod Yusupov" in one["solution"]


def test_done_words():
    from agent.tasks import is_done
    for text in ("✅", "Boldi", "болди", "Тайёр", "готово", "qildim", "tog'irladim", "o'tkazdim", "ochildi"):
        assert is_done(text), text
    for text in ("boldimi?", "hozir", "хоп болади", "qaysi zakaz", "bolmadi"):
        assert not is_done(text), text


def test_answer_belongs_to_the_request_it_follows(tmp_path):
    chat = Chat(tmp_path)
    chat.say("Ravshanbek Komiljonov")
    chat.say("shuni 1c ga qoshib berila sotuvchimiz")
    chat.say("Assalomu aleykum", out=True)
    chat.say("+998 90 123 45 67")
    chat.say("2 kun ochilmiy qoldi magazin habarila bosa")
    chat.say("ochild", out=True, wait=400)
    chat.think()
    (seller,), _ = tasks_of(chat)
    assert seller["status"] == "ответили" and seller["answer"].startswith("Assalomu aleykum")  # «ochild» сказано про магазин
    assert chat.store.thoughts()[-1]["reason"] == "бот не понял вопрос"  # спрятанный номер это не вопрос о телефонах
