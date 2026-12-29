"""Время Ташкента, где бы программа ни работала: часы сервера могут быть в другом поясе."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

TASHKENT = timezone(timedelta(hours=5))  # летнего времени в Узбекистане нет


def at(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, TASHKENT).replace(tzinfo=None)


def now() -> datetime:
    return datetime.now(TASHKENT).replace(tzinfo=None)


def today() -> date:
    return now().date()
