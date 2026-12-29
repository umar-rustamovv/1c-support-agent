"""Комплект для сервера и работа там, где часы идут по другому поясу."""
import base64
import hmac
import io
import re
import sqlite3
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyaes
import pytest

from agent import __main__ as program
from agent import clock
from agent.config import ConfigError

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from pack import KEY_FILE, pack, settings  # noqa: E402

ENV = "TG_API_ID=1\nMODE=следить\nONEC_ODATA_USER=reader\nONEC_WRITE_USER=w\nONEC_WRITE_PASSWORD=secret\n"


@pytest.fixture
def project(tmp_path):
    for name in ("agent/__main__.py", "agent/ocr.ps1", "tools/server_install.ps1", "server_install.bat", "server_status.bat", "login.bat", "requirements.txt",
                 "ИНСТРУКЦИЯ.md", "обучение/фразы.txt", "знания/общее.md", "сотрудники.txt", "data/session.bin", "data/1c.bin", "data/копии/x.json"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x", encoding="utf-8")
    (tmp_path / ".env").write_text(ENV, encoding="utf-8")
    db = sqlite3.connect(tmp_path / "data" / "agent.db")
    db.execute("CREATE TABLE tasks(id)")
    db.execute("INSERT INTO tasks VALUES(7)")
    db.commit()
    db.close()
    return tmp_path


def unlock(data, text):
    key = base64.b64decode(text)
    body, sign = data[:-32], data[-32:]
    assert hmac.compare_digest(sign, hmac.digest(hmac.digest(key, b"mac", "sha256"), body, "sha256"))
    cipher = pyaes.Decrypter(pyaes.AESModeOfOperationCBC(hmac.digest(key, b"enc", "sha256"), body[:16]))
    return cipher.feed(body[16:]) + cipher.feed()


def test_archive_for_the_group_shows_only_code(project):
    with zipfile.ZipFile(pack(project)) as archive:
        names = archive.namelist()
        everything = b"".join(archive.read(name) for name in names)
        assert all(name.startswith("support-bot/") for name in names)
        assert not [name for name in names if name.endswith((".json", ".env", ".db", "session.bin", "1c.bin")) or "сотрудники" in name or KEY_FILE in name]
        key = (project / KEY_FILE).read_text().strip()
        assert b"reader" not in everything and b"SQLite" not in everything and key.encode() not in everything
        inner = zipfile.ZipFile(io.BytesIO(unlock(archive.read("support-bot/private.bin"), key)))
    assert sorted(inner.namelist()) == [".env", "data/agent.db", "сотрудники.txt"]
    env = inner.read(".env").decode()
    assert "ONEC_ODATA_USER=reader" in env and "ONEC_WRITE" not in env and "secret" not in env
    inner.extract("data/agent.db", project / "out")
    copy = sqlite3.connect(project / "out/data/agent.db")
    assert copy.execute("SELECT id FROM tasks").fetchall() == [(7,)]
    copy.close()


def test_key_fits_the_archive_sent_before(project):
    with zipfile.ZipFile(pack(project)) as archive:
        old = archive.read("support-bot/private.bin")
    pack(project)
    assert zipfile.ZipFile(io.BytesIO(unlock(old, (project / KEY_FILE).read_text()))).namelist()


def test_update_carries_no_private_data(project):
    with zipfile.ZipFile(pack(project, update=True)) as archive:
        names = archive.namelist()
    assert "support-bot/agent/__main__.py" in names
    assert not [n for n in names if re.search(r"private|\.env|data/|сотрудники|session|1c", n)]
    assert not (project / KEY_FILE).exists()  # ключ для обновления не нужен
    (project / ".env").write_text(ENV.replace("следить", "отвечать"), encoding="utf-8")
    with pytest.raises(SystemExit):
        pack(project, update=True)


def test_package_is_only_for_silent_mode():
    with pytest.raises(SystemExit):
        settings(ENV.replace("следить", "отвечать"))


def test_code_does_not_use_the_clock_of_the_computer():
    allowed = {"clock.py"}
    for path in (ROOT / "agent").glob("*.py"):
        if path.name not in allowed:
            assert not re.search(r"date\.today|datetime\.now\(\)|time\.(?:localtime|strftime)", path.read_text(encoding="utf-8")), path.name
    ts = datetime(2026, 12, 25, 20, 30, tzinfo=timezone.utc).timestamp()
    assert clock.at(ts) == datetime(2026, 12, 26, 1, 30)  # в Ташкенте уже следующий день
    assert abs(clock.now() - datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=5)) < timedelta(seconds=5)


def test_reason_of_a_failed_start_is_in_the_log(tmp_path, monkeypatch, caplog):
    async def broken(cfg):
        raise ConfigError("Нет входа в Telegram")
    monkeypatch.setattr(program, "_logging", lambda: None)
    monkeypatch.setattr(program, "DATA", tmp_path)
    monkeypatch.setattr(program, "_run", broken)
    monkeypatch.setattr(sys, "argv", ["agent", "run"])
    assert program.main() == 1 and "остановился: Нет входа в Telegram" in caplog.text


def test_installer_is_readable_by_old_powershell():
    text = (ROOT / "tools" / "server_install.ps1").read_bytes()
    assert text.startswith(b"\xef\xbb\xbf")  # без этой метки Windows PowerShell портит русские буквы
