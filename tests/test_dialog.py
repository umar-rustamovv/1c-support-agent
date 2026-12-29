import asyncio

import pytest

from agent.bot import Decision
from agent.config import Config, ConfigError, load
from agent.dialog import HANDOFF, NOTICE, Dialogs, Incoming
from agent.staff import Staff
from agent.store import Store


class Clock:
    now = 1_000_000.0

    def __call__(self):
        return self.now


class Tg:
    def __init__(self):
        self.sent, self.work, self.fail = [], [], False

    async def history(self, chat_id):
        return [("user", "вопрос")]

    async def send(self, chat_id, text):
        if self.fail:
            raise ConnectionError
        self.sent.append((chat_id, text))

    async def post_work(self, text, chat_id=None, name=""):
        self.work.append(text)
        return len(self.work)


class Bot:
    ready = empty = 0

    def __init__(self, *decisions):
        self.decisions, self.calls, self.during, self.saved = list(decisions), 0, None, []
        self.knowledge = self.names = self
        self.asked, self.people, self.taught = [], [], []

    async def decide(self, question, history, chat_id, person):
        self.calls += 1
        self.people.append(person)
        if self.during:
            await self.during()
        d = self.decisions.pop(0) if len(self.decisions) > 1 else self.decisions[0]
        if isinstance(d, Exception):
            raise d
        return d

    def counts(self):
        return {"sellers": 3, "products": 4}

    def teach(self, question, kind):
        self.taught.append((question, kind))
        return question

    def suggest(self, question, answer):
        self.saved.append((question, answer))

    def unanswered(self, question, reason):
        self.asked.append((question, reason))


@pytest.fixture(autouse=True)
def staff_file(tmp_path, monkeypatch):
    path = tmp_path / "сотрудники.txt"
    monkeypatch.setattr("test_dialog.STAFF", path)
    return path


STAFF = None


OK = Decision("reply", "общее", "ru", "Работаем с 9 до 18")


def make(*decisions, **cfg):
    clock, tg, brain = Clock(), Tg(), Bot(*(decisions or (OK,)))
    d = Dialogs(Config(wait_seconds=0, **cfg), Store(":memory:", clock), brain, tg, Staff(STAFF))
    return d, tg, brain, clock


def msg(n, text="вопрос", **values):
    return Incoming(7, n, "Али", text, **values)


def run(*steps):
    async def go():
        for step in steps:
            await step
    asyncio.run(go())


AUTO = {"auto_topics": frozenset({"общее"})}


def test_by_default_nothing_is_sent_to_people():
    d, tg, *_ = make()
    run(d.incoming(msg(1)))
    assert tg.sent == [] and "Черновик №1" in tg.work[0] and "Работаем с 9 до 18" in tg.work[0]


def test_plus_sends_draft_once():
    d, tg, *_ = make()
    run(d.incoming(msg(1)), d.work_message("+", 1), d.work_message("+", 1))
    assert tg.sent == [(7, f"{NOTICE['ru']}\n\nРаботаем с 9 до 18")]
    assert "уже закрыт" in tg.work[-1]


def test_own_text_is_sent_and_saved_for_review():
    d, tg, brain, _ = make()
    run(d.incoming(msg(1)), d.work_message("+ До 20:00", 1))
    assert tg.sent == [(7, "До 20:00")] and brain.saved == [("вопрос", "До 20:00")]


def test_talk_in_work_group_is_never_sent():
    d, tg, *_ = make()
    run(d.incoming(msg(1)), d.work_message("а кто это?", 1), d.work_message("просто текст"), d.work_message("-", 1),
        d.work_message("+", 1))
    assert tg.sent == []


def test_failed_send_can_be_repeated():
    d, tg, *_ = make()
    tg.fail = True
    run(d.incoming(msg(1)), d.work_message("+", 1))
    assert "не отправлен" in tg.work[-1]
    tg.fail = False
    run(d.work_message("+", 1))
    assert len(tg.sent) == 1


def test_auto_topic_answers_and_greets_once():
    d, tg, *_ = make(**AUTO)
    run(d.incoming(msg(1)), d.incoming(msg(2)))
    assert [NOTICE["ru"] in text for _, text in tg.sent] == [True, False]


def test_auto_never_sends_other_topics():
    d, tg, *_ = make(Decision("reply", "долг", "ru", "Долг 5"), **AUTO)
    run(d.incoming(msg(1)))
    assert tg.sent == [] and "Долг 5" in tg.work[0]


def test_teaching_from_work_chat():
    d, tg, brain, _ = make(Decision("human", reason="бот не понял вопрос"), OK)
    run(d.incoming(msg(1, "тел борми")), d.work_message("= Склад", 1))
    assert brain.taught == [("тел борми", "склад")] and "Запомнил" in tg.work[1] and "Работаем с 9 до 18" in tg.work[2]
    run(d.work_message("= чепуха", 3))
    assert len(brain.taught) == 1 and "Темы:" in tg.work[-1] and tg.sent == []


def test_human_request_tells_client_once():
    d, tg, *_ = make(Decision("human", "другое", "uz_latn", "", "жалоба"), **AUTO)
    run(d.incoming(msg(1)), d.incoming(msg(2)))
    assert [t for _, t in tg.sent] == [HANDOFF["uz_latn"]] and "жалоба" in tg.work[0]


def test_several_messages_get_one_answer():
    d, tg, brain, _ = make()

    async def burst():
        await asyncio.gather(*(d.incoming(msg(n, f"часть {n}")) for n in (1, 2, 3)))
    run(burst())
    assert brain.calls == 1 and "часть 1\nчасть 2\nчасть 3" in tg.work[0]


def test_new_message_while_thinking_drops_old_answer():
    d, tg, brain, _ = make(**AUTO)

    async def during():
        brain.during = None
        await d.incoming(msg(2, "передумал"))
    brain.during = during
    run(d.incoming(msg(1)))
    assert brain.calls == 2 and len(tg.sent) == 1


def test_human_reply_silences_bot_for_12_hours():
    d, tg, brain, clock = make(**AUTO)
    run(d.manual_reply(7), d.incoming(msg(1)))
    assert (brain.calls, tg.sent) == (0, [])
    clock.now += 12 * 3600 + 1
    run(d.incoming(msg(2)))
    assert len(tg.sent) == 1


def test_human_reply_while_thinking_wins():
    d, tg, brain, _ = make(**AUTO)
    brain.during = lambda: d.manual_reply(7)
    run(d.incoming(msg(1)))
    assert tg.sent == [] and tg.work == []


def test_human_reply_closes_draft():
    d, tg, *_ = make()
    run(d.incoming(msg(1)), d.manual_reply(7), d.work_message("+", 1))
    assert tg.sent == []


def test_stop_and_start():
    d, tg, brain, _ = make(**AUTO)
    run(d.work_message("Стоп"), d.incoming(msg(1)))
    assert brain.calls == 0
    run(d.work_message("старт"), d.incoming(msg(2)))
    assert len(tg.sent) == 1


def test_limit_calls_human_once():
    d, tg, brain, _ = make(max_per_chat_day=2, **AUTO)
    run(*(d.incoming(msg(n)) for n in range(1, 6)))
    assert brain.calls == 2 and sum("превышен лимит" in t for t in tg.work) == 1


def test_voice_goes_to_human():
    d, tg, brain, _ = make()
    run(d.incoming(msg(1, "", kind="media")))
    assert brain.calls == 0 and "голосовое" in tg.work[0]


def test_failure_goes_to_human():
    d, tg, *_ = make(RuntimeError("что-то сломалось"))
    run(d.incoming(msg(1)))
    assert "сбой программы" in tg.work[0] and tg.sent == []


def test_excluded_and_repeated_messages_are_ignored():
    d, tg, brain, _ = make(exclude_ids=frozenset({7}))
    run(d.incoming(msg(1)))
    assert brain.calls == 0
    d, tg, brain, _ = make()
    run(d.incoming(msg(5)), d.incoming(msg(5)))
    assert brain.calls == 1


def test_new_phone_resets_confirmation():
    d, *_ = make()
    d.store.update_chat(7, phone="901234567", client_key="c1")
    run(d.incoming(msg(1, phone="935555555")))
    assert d.store.chat(7)["client_key"] is None


def test_staff_list_works_without_restart(staff_file):
    d, tg, brain, _ = make()
    run(d.incoming(msg(1)))
    assert brain.people == [None] and "Нет в списке сотрудников, ID 7" in tg.work[0]
    staff_file.write_text("7; Али; склад", encoding="utf-8")
    run(d.incoming(msg(2)))
    assert brain.people[1].rights == {"склад"} and "Нет в списке" not in tg.work[1]
    staff_file.unlink()  # уволили или стёрли список: доступ пропадает сразу
    run(d.incoming(msg(3)))
    assert brain.people[2] is None


def test_staff_pause_is_shorter(staff_file):
    staff_file.write_text("7; Али; склад", encoding="utf-8")
    d, tg, brain, clock = make()
    run(d.manual_reply(7), d.incoming(msg(1)))
    clock.now += 3601
    run(d.incoming(msg(2)))
    assert brain.calls == 1


def test_unanswered_question_is_written_down():
    d, tg, brain, _ = make(Decision("human", "другое", "ru", "", "нет такой функции"))
    run(d.incoming(msg(1, "какая цена у A55? карта 8600 1234 5678 9012")))
    assert brain.asked == [("какая цена у A55? карта [номер карты скрыт]", "нет такой функции")]


def test_whole_way_with_real_bot(staff_file):
    """Сообщение, настоящий бот, черновик, «+», ответ человеку; потом та же тема без черновика."""
    from agent.bot import Bot as RealBot
    from agent.config import KNOWLEDGE
    from agent.knowledge import Knowledge
    from agent.onec_staff import StaffDemo
    staff_file.write_text("7; Акмал Каримов; продажи, склад", encoding="utf-8")
    tg, store = Tg(), Store(":memory:", Clock())
    bot = RealBot(StaffDemo(), store, Knowledge(KNOWLEDGE))
    d = Dialogs(Config(wait_seconds=0, auto_topics=frozenset({"склад"})), store, bot, tg, Staff(staff_file))
    run(d.incoming(msg(1, "сколько я продал сегодня")), d.work_message("+", 1))
    assert "Черновик №1 · продажи" in tg.work[0] and "Каримов Акмал: 3 шт" in tg.sent[0][1]
    run(d.incoming(msg(2, "a55 bormi")), d.incoming(msg(3, "rahmat")), d.work_message("статус"))
    assert "Чиланзар 4 dona" in tg.sent[1][1] and len(tg.sent) == 2
    assert "продавцов 4, товаров 4" in tg.work[-1]


def test_many_chats_at_once_keep_their_own_memory(staff_file):
    """30 человек пишут одновременно: каждому ответ на его вопрос с учётом его прошлых сообщений."""
    from agent.bot import Bot as RealBot
    from agent.config import KNOWLEDGE
    from agent.knowledge import Knowledge
    from agent.onec_staff import StaffDemo
    who = {n: (("Акмал", "Каримов Акмал"), ("Шахзод", "Shahzod Yusupov"), ("Нилуфар", "Рахимова Нилуфар"))[n % 3] for n in range(1, 31)}
    staff_file.write_text("\n".join(f"{n}; Сотрудник {n}; продажи" for n in who), encoding="utf-8")

    class Chats(Tg):
        async def history(self, chat_id):
            return [("user", f"сколько продал {who[chat_id][0]} вчера"), ("assistant", "..."), ("user", "спасибо"), ("user", "а сегодня?")]
    tg, store = Chats(), Store(":memory:")
    bot = RealBot(StaffDemo(), store, Knowledge(KNOWLEDGE))
    d = Dialogs(Config(wait_seconds=0, auto_topics=frozenset({"продажи"})), store, bot, tg, Staff(staff_file))

    async def everybody():
        await asyncio.gather(*(d.incoming(Incoming(n, 5, "Имя", "а сегодня?")) for n in who))
    run(everybody())
    assert sorted(chat for chat, _ in tg.sent) == sorted(who)
    for chat, text in tg.sent:
        assert who[chat][1] in text and not any(name in text for _, name in who.values() if name != who[chat][1]), (chat, text)


def test_config():
    assert load({"AUTO_TOPICS": "общее, долг", "EXCLUDE_IDS": "1, 2"}).auto_topics == {"общее", "долг"}
    for env in ({"AUTO_TOPICS": "другое"}, {"AUTO_TOPICS": "всё"}, {"TG_API_ID": "abc"}):
        with pytest.raises(ConfigError):
            load(env)
