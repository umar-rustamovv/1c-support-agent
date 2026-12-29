"""Номер заказа и ошибка 1С с фото экрана. Текст читает встроенное в Windows распознавание (ocr.ps1): бесплатно и без интернета.

Само фото не хранится: файл живёт, пока его читают. В базу идут только номер заказа и вид ошибки, не весь текст, на фото бывают паспорта и карты.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

log = logging.getLogger(__name__)
SCRIPT, LIMIT = Path(__file__).with_name("ocr.ps1"), 60  # секунд на пачку фото
PREFIXES = "ON QQ MA FN RN SA NM YS SB YY ME WS QN QV FA VG FU AJ HN OP".split()
_LIKE = str.maketrans("АВЕКМНОРСТУХЅ05", "ABEKMNOPCTYXSOS")  # русские буквы и цифры, похожие на латинские
_EVEN = {"OH": "ON", "OO": "QQ", "OQ": "QQ", "QO": "QQ", "PH": "RN", "PN": "RN", "RH": "RN", "FH": "FN", "HM": "NM", "SV": "SB"}
_NUMBER = re.compile(r"(?<![^\W\d_])([A-ZА-ЯЅ05]{2})\s?[-–—]\s?(\d)([\d&])\s?[/\\|\[\]fijltIJ1!,]?\s?([\dOОoо&]{5})(?!\d)")
_ORDER = re.compile(r"(?:3a[^\s]{1,4}|зака[зэ]|KnneHTa|клиента)[^\n]{0,18}$", re.I)  # «Заказ клиента», как его видит английское распознавание
ERRORS = (
    ("права", r"недостаточно \w{3,5} на исп|нет прав|нарушение прав"),
    ("занят", r"ошибка бло?[кп]\w*ровки|уже за[бп]\w*ирован"),
    ("икпу", r"маркировки не соответ"),
    ("маркировка", r"ошибка проверки маркировки|маркировка использ"),
    ("не проводится", r"не удалось провести"),
    ("остаток", r"не хватает|недостаточно товар|превышен\w* остат|нет на складе"),
    ("связь", r"ошибка \w{2,5} при обращении к серверу|ошибка при отправке запроса на сервер"))


def orders(text: str) -> list[str]:
    """Номера заказов с фото: сначала те, что стоят после «Заказ клиента» или видны чаще."""
    seen: Counter = Counter()
    for m in _NUMBER.finditer(text):
        name = m[1].translate(_LIKE)
        name = _EVEN.get(name, name)
        year = m[2] + ("6" if m[3] == "&" else m[3])
        if name in PREFIXES and 22 <= int(year) <= 39:
            tail = re.sub("[OОoо]", "0", m[4]).replace("&", "6")
            seen[f"{name}-{year}/{tail}"] += 3 if _ORDER.search(text[:m.start()]) else 1
    return [number for number, _ in seen.most_common()]


def main_order(text: str) -> str:
    """Один заказ, о котором фото. Несколько одинаково заметных (список): пусто, угадывать нельзя."""
    found = orders(text)
    weight = Counter({n: 0 for n in found})
    for m in _NUMBER.finditer(text):
        for n in orders(m[0]):
            weight[n] += 3 if _ORDER.search(text[:m.start()]) else 1
    top = weight.most_common(2)
    return "" if not top or len(top) > 1 and top[0][1] == top[1][1] else top[0][0]


def error(text: str) -> str:
    return next((name for name, pattern in ERRORS if re.search(pattern, text, re.I)), "")


def recognize(files: list[Path], language: str = "en-US") -> dict[str, str]:
    """{имя файла: текст}. Нет распознавания на этом компьютере: пусто, бот работает как раньше."""
    try:
        answer = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT), "-Language", language],
                                input="\n".join(map(str, files)) + "\n", capture_output=True, text=True, encoding="utf-8", timeout=LIMIT,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
        rows = [json.loads(line) for line in answer.stdout.splitlines() if line.startswith("{")]
    except (OSError, subprocess.SubprocessError, ValueError) as problem:
        log.warning("фото не прочитать: %s", type(problem).__name__)
        return {}
    if not rows and answer.stderr:
        log.warning("фото не прочитать: %s", answer.stderr.strip().splitlines()[0][:200])
    return {Path(row["file"]).name: row["text"] or "" for row in rows}


def note(latin: str, russian: str) -> str:
    """Приписка к сообщению: «[на фото: ON-26/00001; ошибка: права]». Пусто, если ничего полезного."""
    number = main_order(latin) or main_order(russian)
    wrong = error(russian)
    parts = ([number] if number else []) + ([f"ошибка: {wrong}"] if wrong else [])
    return f"[на фото: {'; '.join(parts)}]" if parts else ""


def look(picture: bytes) -> str:
    """Приписка по одному фото."""
    with tempfile.TemporaryDirectory(prefix="support-") as folder:
        file = Path(folder) / "p.jpg"
        file.write_bytes(picture)
        latin = recognize([file]).get(file.name, "")
        return note(latin, recognize([file], "ru").get(file.name, "") if latin else "")
