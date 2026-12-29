"""Настройки из файла .env в папке проекта."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
KNOWLEDGE = ROOT / "знания"

# Темы, которые можно разрешить отвечать без сотрудника. «другое» всегда идёт сотруднику.
TOPICS = ("общее", "продажи", "заказы", "долг", "платежи", "склад", "закупки", "другое")


MODES = ("следить", "отвечать")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    tg_api_id: int = 0
    tg_api_hash: str = field(default="", repr=False)
    tg_account_id: int = 0
    work_chat: int = 0  # 0: «Избранное» самого аккаунта
    auto_topics: frozenset[str] = frozenset()  # пусто: только черновики
    exclude_ids: frozenset[int] = frozenset()
    only_watch: bool = True  # следить молча; отвечать людям бот начинает, только если это явно разрешили

    odata_url: str = field(default="", repr=False)
    odata_user: str = field(default="", repr=False)
    odata_password: str = field(default="", repr=False)

    wait_seconds: float = 12  # в чатах магазинов половина пауз внутри просьбы до 9 секунд
    human_pause_hours: float = 12
    staff_pause_hours: float = 1  # коллега ответил руками: дальше сотруднику снова может ответить бот
    max_per_chat_day: int = 20
    max_per_staff_day: int = 100
    max_per_hour: int = 60
    keep_days: int = 90


def _int(env, name: str, default: int = 0) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ConfigError(f"{name} в .env должно быть числом") from None


def _ids(env, name: str) -> frozenset[int]:
    try:
        return frozenset(int(p) for p in env.get(name, "").replace(";", ",").split(",") if p.strip())
    except ValueError:
        raise ConfigError(f"{name} в .env: только числа через запятую") from None


def load(env=None) -> Config:
    if env is None:
        load_dotenv(ROOT / ".env", override=True)
        env = os.environ
    topics = frozenset(t.strip().lower() for t in env.get("AUTO_TOPICS", "").split(",") if t.strip())
    wrong = topics - set(TOPICS[:-1])
    if wrong:
        raise ConfigError(f"AUTO_TOPICS: неизвестно «{', '.join(sorted(wrong))}», можно: {', '.join(TOPICS[:-1])}")
    mode = env.get("MODE", "").strip().lower() or MODES[0]
    if mode not in MODES:
        raise ConfigError(f"MODE в .env: можно {' или '.join(MODES)}")
    return Config(
        only_watch=mode == MODES[0],
        tg_api_id=_int(env, "TG_API_ID"),
        tg_api_hash=env.get("TG_API_HASH", "").strip(),
        tg_account_id=_int(env, "TG_ACCOUNT_ID"),
        work_chat=_int(env, "WORK_CHAT"),
        auto_topics=topics,
        exclude_ids=_ids(env, "EXCLUDE_IDS"),
        odata_url=env.get("ONEC_ODATA_URL", "").strip(),
        odata_user=env.get("ONEC_ODATA_USER", "").strip(),
        odata_password=env.get("ONEC_ODATA_PASSWORD", "").strip(),
        max_per_chat_day=_int(env, "MAX_PER_CHAT_DAY", Config.max_per_chat_day),
        max_per_staff_day=_int(env, "MAX_PER_STAFF_DAY", Config.max_per_staff_day),
        max_per_hour=_int(env, "MAX_PER_HOUR", Config.max_per_hour),
    )
