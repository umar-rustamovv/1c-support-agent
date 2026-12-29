"""Журнал и состояние чатов в SQLite (data/agent.db)."""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS chats(
    chat_id INTEGER PRIMARY KEY,
    phone TEXT,                       -- подтверждён самим Telegram, только цифры
    client_key TEXT,                  -- ссылка на контрагента в 1С после проверки телефона
    paused_until REAL DEFAULT 0,      -- до какого времени отвечает сотрудник
    noticed INTEGER DEFAULT 0,        -- уже сказали, что отвечает помощник
    last_msg INTEGER DEFAULT 0        -- последнее обработанное сообщение
);
CREATE TABLE IF NOT EXISTS log(
    id INTEGER PRIMARY KEY, ts REAL, chat_id INTEGER, event TEXT,
    question TEXT, reply TEXT, topic TEXT, note TEXT
);
CREATE INDEX IF NOT EXISTS log_ts ON log(ts);
CREATE TABLE IF NOT EXISTS drafts(
    id INTEGER PRIMARY KEY, ts REAL, chat_id INTEGER, work_msg INTEGER,
    question TEXT, reply TEXT, topic TEXT, status TEXT DEFAULT 'ждёт'
);
CREATE TABLE IF NOT EXISTS events(ts REAL, chat_id INTEGER, kind TEXT);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
CREATE TABLE IF NOT EXISTS kv(name TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS watched(   -- режим «следить»: переписка, пароли и карты скрыты до записи
    chat_id INTEGER, msg_id INTEGER, ts REAL, ours INTEGER, kind TEXT, text TEXT, name TEXT, thought INTEGER DEFAULT 0,
    PRIMARY KEY(chat_id, msg_id)
);
CREATE TABLE IF NOT EXISTS thoughts(  -- что бот ответил бы сам
    id INTEGER PRIMARY KEY, ts REAL, chat_id INTEGER, name TEXT, last_msg INTEGER,
    question TEXT, kind TEXT, action TEXT, reply TEXT, solution TEXT, reason TEXT
);
CREATE TABLE IF NOT EXISTS tasks(     -- что просили сделать: память, по сроку не удаляется
    id INTEGER PRIMARY KEY, ts REAL, chat_id INTEGER, msg_id INTEGER, name TEXT, kind TEXT, orders TEXT,
    question TEXT, solution TEXT, status TEXT DEFAULT 'ждёт', answer TEXT DEFAULT '', UNIQUE(chat_id, msg_id)
);
"""


class Store:
    def __init__(self, path: Path | str, now=time.time) -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        # Чаты отвечают одновременно из разных потоков: SQLite в Python сам ставит такие запросы в очередь.
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.now = now

    # ── чаты ──
    def chat(self, chat_id: int) -> sqlite3.Row:
        self.db.execute("INSERT OR IGNORE INTO chats(chat_id) VALUES(?)", (chat_id,))
        return self.db.execute("SELECT * FROM chats WHERE chat_id=?", (chat_id,)).fetchone()

    def update_chat(self, chat_id: int, **values) -> None:
        self.chat(chat_id)
        allowed = {"phone", "client_key", "paused_until", "noticed", "last_msg"}
        assert set(values) <= allowed
        sets = ", ".join(f"{name}=?" for name in values)
        self.db.execute(f"UPDATE chats SET {sets} WHERE chat_id=?", (*values.values(), chat_id))

    # ── счётчики для лимитов ──
    def add_event(self, chat_id: int, kind: str) -> None:
        self.db.execute("INSERT INTO events VALUES(?,?,?)", (self.now(), chat_id, kind))

    def count(self, kind: str, seconds: float, chat_id: int | None = None) -> int:
        sql, args = "SELECT COUNT(*) FROM events WHERE kind=? AND ts>?", [kind, self.now() - seconds]
        if chat_id is not None:
            sql, args = sql + " AND chat_id=?", args + [chat_id]
        return self.db.execute(sql, args).fetchone()[0]

    # ── журнал ──
    def log(self, chat_id: int, event: str, question="", reply="", topic="", note="") -> None:
        self.db.execute(
            "INSERT INTO log(ts,chat_id,event,question,reply,topic,note) VALUES(?,?,?,?,?,?,?)",
            (self.now(), chat_id, event, question, reply, topic, note),
        )

    # ── черновики ──
    def add_draft(self, chat_id: int, question: str, reply: str, topic: str) -> int:
        return self.db.execute(
            "INSERT INTO drafts(ts,chat_id,question,reply,topic) VALUES(?,?,?,?,?)",
            (self.now(), chat_id, question, reply, topic),
        ).lastrowid

    def set_draft(self, draft_id: int, **values) -> None:
        assert set(values) <= {"work_msg", "status"}
        sets = ", ".join(f"{name}=?" for name in values)
        self.db.execute(f"UPDATE drafts SET {sets} WHERE id=?", (*values.values(), draft_id))

    def draft_by_message(self, work_msg: int) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM drafts WHERE work_msg=?", (work_msg,)).fetchone()

    def expire_drafts(self, chat_id: int, status: str) -> None:
        self.db.execute("UPDATE drafts SET status=? WHERE chat_id=? AND status='ждёт'", (status, chat_id))

    def waiting_drafts(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM drafts WHERE status='ждёт'").fetchone()[0]

    # ── режим «следить» ──
    def watch(self, chat_id: int, msg_id: int, ts: float, ours: bool, kind: str, text: str, name: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO watched(chat_id,msg_id,ts,ours,kind,text,name) VALUES(?,?,?,?,?,?,?)",
                        (chat_id, msg_id, ts, int(ours), kind, text, name))

    def add_note(self, chat_id: int, msg_id: int, note: str) -> None:
        """Приписать к сообщению, что прочитано с его фото."""
        self.db.execute("UPDATE watched SET text=CASE WHEN text='[фото или голос]' THEN '[фото] ' ELSE text||' ' END||? WHERE chat_id=? AND msg_id=? AND text NOT LIKE '%[на фото:%'",
                        (note, chat_id, msg_id))

    def watched_count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM watched").fetchone()[0]

    def watched_newest(self) -> float:
        return self.db.execute("SELECT COALESCE(MAX(ts),0) FROM watched").fetchone()[0]

    def watched_last(self, chat_id: int) -> int:
        return self.db.execute("SELECT COALESCE(MAX(msg_id),0) FROM watched WHERE chat_id=?", (chat_id,)).fetchone()[0]

    def watched_before(self, chat_id: int, msg_id: int) -> str:
        row = self.db.execute("SELECT text FROM watched WHERE chat_id=? AND msg_id<? ORDER BY msg_id DESC LIMIT 1", (chat_id, msg_id)).fetchone()
        return row["text"] if row else ""

    def watched_new(self) -> list[tuple[int, int]]:
        """Чаты с необдуманными сообщениями: (чат, первое из них)."""
        return [tuple(row) for row in self.db.execute(
            "SELECT chat_id, MIN(msg_id) FROM watched WHERE ours=0 AND thought=0 GROUP BY chat_id")]

    def watched_since(self, chat_id: int, msg_id: int) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM watched WHERE chat_id=? AND msg_id>=? ORDER BY msg_id", (chat_id, msg_id)).fetchall()

    def watched_history(self, chat_id: int, before: int, limit: int) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM watched WHERE chat_id=? AND msg_id<? ORDER BY msg_id DESC LIMIT ?",
                               (chat_id, before, limit)).fetchall()[::-1]

    def was_sent(self, text: str) -> bool:
        """Это сообщение отправил сам бот, когда ещё отвечал."""
        return bool(self.db.execute("SELECT 1 FROM log WHERE reply=? AND event IN ('ответил бот','передано сотруднику') LIMIT 1", (text,)).fetchone())

    def thought(self, rows, question: str, kind: str, action: str, reply: str, solution: str, reason: str) -> None:
        last = rows[-1]
        self.db.execute("INSERT INTO thoughts(ts,chat_id,name,last_msg,question,kind,action,reply,solution,reason) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (last["ts"], last["chat_id"], last["name"], last["msg_id"], question, kind, action, reply, solution, reason))
        self.db.executemany("UPDATE watched SET thought=1 WHERE chat_id=? AND msg_id=?", [(r["chat_id"], r["msg_id"]) for r in rows])

    def thoughts(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM thoughts ORDER BY ts, id").fetchall()

    def human_answer(self, chat_id: int, after: int, seconds: float) -> tuple[str, float] | None:
        """Что ответил человек и через сколько секунд: его сообщения подряд, не больше трёх."""
        asked = self.db.execute("SELECT ts FROM watched WHERE chat_id=? AND msg_id=?", (chat_id, after)).fetchone()
        rows = self.db.execute("SELECT * FROM watched WHERE chat_id=? AND msg_id>? ORDER BY msg_id LIMIT 60", (chat_id, after)).fetchall()
        first = next((n for n, row in enumerate(rows) if row["ours"]), None)
        if asked is None or first is None or rows[first]["ts"] - asked["ts"] > seconds:
            return None
        texts = []
        for row in rows[first:first + 3]:
            if not row["ours"]:
                break
            texts.append(row["text"])
        return "\n".join(texts), rows[first]["ts"] - asked["ts"]

    # ── задачи ──
    def task_add(self, thought, kind: str, orders: str) -> None:
        self.db.execute("INSERT INTO tasks(ts,chat_id,msg_id,name,kind,orders,question,solution) VALUES(?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(chat_id,msg_id) DO UPDATE SET kind=excluded.kind, solution=excluded.solution",
                        (thought["ts"], thought["chat_id"], thought["last_msg"], thought["name"], kind, orders, thought["question"], thought["solution"]))

    def tasks(self, open_only: bool = False) -> list[sqlite3.Row]:
        where = " WHERE status<>'сделано'" if open_only else ""
        return self.db.execute(f"SELECT * FROM tasks{where} ORDER BY ts, id").fetchall()

    def task_answer(self, task_id: int, status: str, answer: str) -> None:
        self.db.execute("UPDATE tasks SET status=?, answer=? WHERE id=?", (status, answer, task_id))

    def our_answers(self, chat_id: int, after: int, until: float, talk_except: str = "") -> list[str]:
        """Что люди из аккаунта написали после просьбы и до следующей задачи этого чата.
        talk_except: остановиться на любом следующем разговоре, кроме этого вида."""
        end = self.db.execute("SELECT MIN(msg_id) FROM tasks WHERE chat_id=? AND msg_id>?", (chat_id, after)).fetchone()[0]
        if talk_except:
            talk = self.db.execute("SELECT MIN(last_msg) FROM thoughts WHERE chat_id=? AND last_msg>? AND kind<>?", (chat_id, after, talk_except)).fetchone()[0]
            end = min(filter(None, (end, talk)), default=None)
        return [row["text"] for row in self.db.execute("SELECT text FROM watched WHERE chat_id=? AND msg_id>? AND msg_id<? AND ts<? AND ours=1 ORDER BY msg_id",
                                                      (chat_id, after, end or 1 << 62, until))]

    def bot_answer(self, chat_id: int, after: float, seconds: float) -> str:
        row = self.db.execute("SELECT reply FROM log WHERE chat_id=? AND event='ответил бот' AND ts>? AND ts<? ORDER BY id LIMIT 1",
                              (chat_id, after, after + seconds)).fetchone()
        return row["reply"] if row else ""

    def forget_thought(self, thought) -> None:
        before = self.db.execute("SELECT COALESCE(MAX(last_msg),0) FROM thoughts WHERE chat_id=? AND last_msg<?", (thought["chat_id"], thought["last_msg"])).fetchone()[0]
        self.db.execute("DELETE FROM thoughts WHERE id=?", (thought["id"],))
        self.db.execute("UPDATE watched SET thought=0 WHERE chat_id=? AND msg_id>? AND msg_id<=? AND ours=0", (thought["chat_id"], before, thought["last_msg"]))

    # ── общие флаги ──
    def get(self, name: str, default: str = "") -> str:
        row = self.db.execute("SELECT value FROM kv WHERE name=?", (name,)).fetchone()
        return row["value"] if row else default

    def put(self, name: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (name, value))

    def purge(self, days: int) -> None:
        edge = self.now() - days * 86400
        for table in ("log", "drafts", "events", "watched", "thoughts"):
            self.db.execute(f"DELETE FROM {table} WHERE ts<?", (edge,))

    def close(self) -> None:
        self.db.close()
