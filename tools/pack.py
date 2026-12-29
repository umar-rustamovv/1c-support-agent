"""Собирает комплект для сервера: python tools/pack.py

support-bot.zip            код и private.bin: настройки, сотрудники и память бота, зашифрованы. Архив можно отправлять в группу.
КЛЮЧ_ДЛЯ_СЕРВЕРА.txt       ключ к private.bin, один на все сборки, чтобы подходил и к уже отправленному архиву. Его не отправлять никуда, только вставить в окно установки.
Одним и тем же архивом ставят и обновляют: на сервере, где бот уже стоит, private.bin удаляется нетронутым.
Вход в Telegram и вход 1С для записи не кладутся: они зашифрованы под этот компьютер. На сервере вход в Telegram делают заново.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import re
import secrets
import sqlite3
import sys
import tempfile
import zipfile
from pathlib import Path

import pyaes  # ставится вместе с Telethon

ROOT = Path(__file__).resolve().parent.parent
TOP, KEY_FILE = "support-bot", "КЛЮЧ_ДЛЯ_СЕРВЕРА.txt"
CODE = ["agent/*.py", "agent/*.ps1", "tools/server_install.ps1", "server_install.bat", "server_status.bat", "login.bat", "requirements.txt", "ИНСТРУКЦИЯ.md",
        "обучение/*.txt", "знания/*.md"]


def settings(text: str) -> str:
    """Настройки без входа 1С для записи. Комплект собирается только для режима «следить»."""
    if not re.search(r"(?m)^MODE=следить\s*$", text):
        raise SystemExit("В .env не MODE=следить: комплект не собран")
    return "\n".join(line for line in text.splitlines() if not line.startswith("ONEC_WRITE_")) + "\n"


def snapshot(source: Path, target: Path) -> None:
    """Целая копия базы, даже если бот сейчас в неё пишет."""
    old, new = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True), sqlite3.connect(target)
    try:
        old.backup(new)
    finally:
        old.close()
        new.close()


def lock(data: bytes, key: bytes) -> bytes:
    """AES-256-CBC и подпись HMAC-SHA256: испорченный файл или чужой ключ установщик заметит до расшифровки."""
    iv = secrets.token_bytes(16)
    cipher = pyaes.Encrypter(pyaes.AESModeOfOperationCBC(hmac.digest(key, b"enc", hashlib.sha256), iv))
    body = iv + cipher.feed(data) + cipher.feed()
    return body + hmac.digest(hmac.digest(key, b"mac", hashlib.sha256), body, hashlib.sha256)


def private(root: Path) -> bytes:
    inner = io.BytesIO()
    with tempfile.TemporaryDirectory() as folder, zipfile.ZipFile(inner, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(".env", settings((root / ".env").read_text(encoding="utf-8-sig")))
        archive.write(root / "сотрудники.txt", "сотрудники.txt")
        snapshot(root / "data" / "agent.db", Path(folder) / "agent.db")
        archive.write(Path(folder) / "agent.db", "data/agent.db")
    return inner.getvalue()


def pack(root: Path, update: bool = False) -> Path:
    """update: только код. На сервере свои настройки, вход и память, личные данные туда второй раз не везём."""
    settings((root / ".env").read_text(encoding="utf-8-sig"))  # не «следить»: остановиться
    if not update:
        file, hidden = root / KEY_FILE, private(root)
        key = base64.b64decode(file.read_text(encoding="ascii")) if file.exists() else secrets.token_bytes(32)
    out = root / f"{TOP}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for pattern in CODE:
            files = sorted(root.glob(pattern))
            if not files:
                raise SystemExit(f"нет файла {pattern}")
            for path in files:
                archive.write(path, f"{TOP}/{path.relative_to(root).as_posix()}")
        if not update:
            archive.writestr(f"{TOP}/private.bin", lock(hidden, key))
    if not update:
        file.write_text(base64.b64encode(key).decode() + "\n", encoding="ascii")
    return out


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    done = pack(ROOT)
    print(f"Готово: {done.name} ({done.stat().st_size // 1024} КБ), ключ в файле {KEY_FILE}")
