"""База знаний: файлы знания/*.md, пары «В: вопрос» и «О: ответ». Без ответа бот зовёт человека."""
from __future__ import annotations

import re
from pathlib import Path

from . import clock

REVIEW = "на_проверку"
UNANSWERED = "вопросы_без_ответа.md"
_PAIR = re.compile(r"^В:[ \t]*(.*?)\n+О:[ \t]*(.*?)(?=\n+В:|\n+#|\Z)", re.S | re.M)


def parse(text: str) -> list[tuple[str, str]]:
    return [(q.strip(), a.strip()) for q, a in _PAIR.findall(text.replace("\r\n", "\n")) if q.strip()]


class Knowledge:
    """Перечитывается сама, когда файлы меняются."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._stamp: tuple | None = None
        self._pairs: list[tuple[str, str]] = []

    def pairs(self) -> list[tuple[str, str]]:
        files = sorted(self.folder.glob("*.md"))
        stamp = tuple((f.name, f.stat().st_mtime_ns) for f in files)
        if stamp != self._stamp:
            self._pairs = [pair for file in files for pair in parse(file.read_text(encoding="utf-8-sig"))]
            self._stamp = stamp
        return self._pairs

    def questions(self) -> list[str]:
        return [question for question, _ in self.pairs()]

    def answer(self, number: int) -> str:
        return self._pairs[number][1] if number < len(self._pairs) else ""

    @property
    def ready(self) -> int:
        return sum(bool(answer) for _, answer in self.pairs())

    @property
    def empty(self) -> int:
        return len(self.pairs()) - self.ready

    def suggest(self, question: str, answer: str) -> None:
        """Ответ сотрудника вместо черновика: на проверку, в работу попадёт после переноса в знания/*.md."""
        folder = self.folder / REVIEW
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / f"{clock.now():%Y-%m-%d}.md").open("a", encoding="utf-8") as file:
            file.write(f"В: {question.strip()}\nО: {answer.strip()}\n\n")

    def unanswered(self, question: str, reason: str) -> None:
        """На что бот не смог ответить: видно, каких ответов и функций 1С не хватает."""
        folder = self.folder / REVIEW
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / UNANSWERED).open("a", encoding="utf-8") as file:
            file.write(f"- {clock.now():%d.%m.%Y %H:%M} | {' '.join(question.split())} | {reason}\n")
