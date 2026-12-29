"""Список сотрудников с правами: файл сотрудники.txt. Перечитывается сам, перезапуск не нужен."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .config import ROOT

FILE = ROOT / "сотрудники.txt"
RIGHTS = ("продажи", "заказы", "склад", "закупки")
TESTER = "тест"  # показывать решение просьб прямо в чате, в «всё» не входит


@dataclass(frozen=True)
class Person:
    id: int
    name: str
    rights: frozenset[str]


def parse(text: str) -> tuple[dict[int, Person], list[str]]:
    """({id: сотрудник}, ошибки). Строка с ошибкой доступа не даёт."""
    people: dict[int, Person] = {}
    errors: list[str] = []
    for number, line in enumerate(text.splitlines(), 1):
        line = line.split("#")[0].strip()
        if not line:
            continue
        parts = [part.strip() for part in line.split(";")]
        if len(parts) != 3 or not parts[0].isdigit():
            errors.append(f"строка {number}: нужно «ID; Имя; права»")
            continue
        rights = {right.strip().lower() for right in parts[2].split(",") if right.strip()}
        if rights & {"всё", "все"}:
            rights = rights - {"всё", "все"} | set(RIGHTS)
        if not rights or rights - {*RIGHTS, TESTER}:
            errors.append(f"строка {number}: права только {', '.join(RIGHTS)}, {TESTER} или всё")
        elif int(parts[0]) in people:
            errors.append(f"строка {number}: ID {parts[0]} уже есть выше")
        else:
            people[int(parts[0])] = Person(int(parts[0]), parts[1], frozenset(rights))
    return people, errors


class Staff:
    def __init__(self, path: Path = FILE) -> None:
        self.path = path
        self._stamp: int | None = None
        self._people: dict[int, Person] = {}
        self.errors: list[str] = []

    def people(self) -> dict[int, Person]:
        # Нет файла: нет и доступа. Старый список в памяти не оставляем.
        stamp = self.path.stat().st_mtime_ns if self.path.exists() else 0
        if stamp != self._stamp:
            text = self.path.read_text(encoding="utf-8-sig") if stamp else ""
            self._people, self.errors = parse(text)
            self._stamp = stamp
        return self._people

    def get(self, user_id: int) -> Person | None:
        return self.people().get(user_id)
