"""python tests/phrases.py: как бот понимает фразы, которых нет в обучении."""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agent.bot import Bot  # noqa: E402
from agent.config import KNOWLEDGE  # noqa: E402
from agent.knowledge import Knowledge  # noqa: E402
from agent.onec_staff import StaffDemo  # noqa: E402
from agent.staff import RIGHTS, Person  # noqa: E402
from agent.store import Store  # noqa: E402

TODAY = date(2026, 12, 25)
# Чем должен кончиться вопрос каждого вида
RESULT = {"продажи": "reply продажи", "заказ": "reply заказы", "заказы клиента": "reply заказы", "долг": "reply долг",
          "оплаты": "reply платежи", "склад": "reply склад", "закупки": "reply закупки", "курс": "reply общее",
          "привет": "reply общее", "помощь": "reply общее", "кто ты": "reply общее", "спасибо": "silent другое"}


def check(file: str):
    """([(фраза, ожидали, получили, чего не хватило)] только ошибки, сколько всего фраз)"""
    bot = Bot(StaffDemo(), Store(":memory:"), Knowledge(KNOWLEDGE), today=lambda: TODAY)
    person, wrong, total = Person(1, "Акмал Каримов", frozenset(RIGHTS)), [], 0
    for line in (Path(__file__).parent / file).read_text(encoding="utf-8").splitlines():
        if line.startswith("#") or not line.strip():
            continue
        kind, phrase, slots = (part.strip() for part in line.split("|"))
        total += 1
        got, missed = bot.mind.ask(phrase, TODAY), []
        for slot in slots.split():
            ok = {"o": lambda: got.orders == ("ON-26/00001",), "i": lambda: bool(got.items), "m": lambda: got.me,
                  "s": lambda: list(got.sellers) == [slot],
                  "d": lambda: got.dates and [d.day for d in got.dates] == [int(x) for x in slot[1:].split("-")]}[slot[0]]()
            missed += [] if ok else [slot]
        d = bot._decide(phrase, [], 1, person)
        result = d.action if d.action == "human" else f"{d.action} {d.topic}"
        if result != RESULT.get(kind, "human") or missed:
            wrong.append((phrase, kind, f"{result} [{got.kind or '-'} {got.score}]", " ".join(missed)))
    return wrong, total


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for name in sys.argv[1:] or ["новые_фразы.txt"]:
        errors, count = check(name)
        for error in errors:
            print(*error, sep=" | ")
        print(f"{name}: верно {count - len(errors)} из {count}")
