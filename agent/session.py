"""Файлы входа: Telegram (data/session.bin) и 1С для записи (data/1c.bin). Зашифрованы Windows (DPAPI).

Telegram: ключ привязан к компьютеру, а не к пользователю, иначе автозапуск без входа в Windows не смог бы его открыть.
Скопированный на другой компьютер файл не откроется, но на этом компьютере его защищают только права на папку.
1С (personal=True): ключ привязан ещё и к учётной записи Windows, другой пользователь этого компьютера файл не откроет.
"""
from __future__ import annotations

import ctypes
from pathlib import Path

from .config import DATA

FILE = DATA / "session.bin"
_QUIET, _MACHINE = 0x1, 0x4  # без окон; ключ компьютера, а не пользователя


class _Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.POINTER(ctypes.c_char))]


def _crypt(function: str, data: bytes, personal: bool = False) -> bytes:
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    buffer = ctypes.create_string_buffer(data, len(data))
    source, out = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), _Blob()
    if not getattr(crypt32, function)(ctypes.byref(source), None, None, None, None, _QUIET if personal else _QUIET | _MACHINE, ctypes.byref(out)):
        raise OSError("Windows не смогла прочитать файл входа. Войдите заново: " + ("login1c.bat" if personal else "login.bat"))
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        kernel32.LocalFree(ctypes.cast(out.data, ctypes.c_void_p))


def save(session: str, path: Path = FILE, personal: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_crypt("CryptProtectData", session.encode(), personal))


def load(path: Path = FILE, personal: bool = False) -> str:
    return _crypt("CryptUnprotectData", path.read_bytes(), personal).decode() if path.exists() else ""
