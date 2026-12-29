"""Архив и команда со ссылкой в личный чат, через бота другого проекта: python tools/send_link.py ПАПКА_ПРОЕКТА ID_ЧЕЛОВЕКА [--update]

--update: бот на сервере уже стоит. В архиве только код, установка ничего не спросит.

Токен читается из .env того проекта и здесь не сохраняется. Он виден в ссылке, поэтому чат только личный, не группа.
Разрешение пользователя 25.12.2026: бот «Закрытие месяца», получатель 123456789.
"""
from __future__ import annotations

import hashlib
import html
import sys
from pathlib import Path

import requests
from dotenv import dotenv_values
from pack import KEY_FILE, ROOT, pack

API = "https://api.telegram.org"
FIRST = (f"Потом она спросит ключ (файл {KEY_FILE} на вашем компьютере), телефон аккаунта поддержки и код. ", "Установка бота Support на сервер")
UPDATE = ("Ключ, телефон и код она <b>не спросит</b>: вход, настройки и память бота остаются на месте. Если вдруг спросит ключ, остановитесь: это не та папка. ",
          "Обновление бота Support на сервере")
COMMAND = r"""$ProgressPreference='SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol='Tls12'; $z="$env:TEMP\support-bot.zip"; Invoke-WebRequest 'ZIPURL' -OutFile $z -UseBasicParsing -ErrorAction Stop; Expand-Archive $z -DestinationPath C:\ -Force -ErrorAction Stop; Remove-Item $z; powershell -NoProfile -ExecutionPolicy Bypass -File C:\support-bot\tools\server_install.ps1"""


def main(project: str, chat: str, update: bool = False) -> None:
    if not chat.isdigit():
        sys.exit("Только личный чат: в ссылке виден токен бота")
    token = (dotenv_values(Path(project) / ".env", encoding="utf-8-sig").get("TELEGRAM_BOT_TOKEN") or "").strip()
    if not token:
        sys.exit("В .env того проекта нет TELEGRAM_BOT_TOKEN")

    def call(method: str, files=None, **params):
        try:
            data = requests.post(f"{API}/bot{token}/{method}", data=params, files=files, timeout=40).json()
        except (requests.RequestException, ValueError) as error:
            sys.exit(f"Telegram {method}: {str(error).replace(token, '<токен>')}")
        if not data.get("ok"):
            sys.exit(f"Telegram {method}: {data.get('description')}")
        return data["result"]

    who = call("getChat", chat_id=chat)
    if who["type"] != "private":
        sys.exit("Это не личный чат, не отправляю")
    archive = pack(ROOT, update).read_bytes()
    asks, title = UPDATE if update else FIRST
    doc = call("sendDocument", files={"document": ("support-bot.zip", archive)}, chat_id=chat,
               caption=f"📦 {title}: только следит и запоминает. Команда в следующем сообщении.")
    link = f"{API}/file/bot{token}/" + call("getFile", file_id=doc["document"]["file_id"])["file_path"]
    try:
        same = hashlib.sha256(requests.get(link, timeout=40).content).digest() == hashlib.sha256(archive).digest()
    except requests.RequestException as error:
        sys.exit(f"Ссылка не открылась: {type(error).__name__}")
    if not same:
        sys.exit("По ссылке скачался другой файл, команду не отправляю")
    call("sendMessage", chat_id=chat, parse_mode="HTML", disable_web_page_preview="true",
         text=f"🖥 <b>{title}</b>\nОткройте на сервере PowerShell <b>от администратора</b>, нажмите на команду ниже, "
              f"она скопируется, и вставьте её. {asks}"
              "В конце будет <b>ГОТОВО</b>.\nСсылка живёт около часа. Никому не пересылайте: внутри токен бота.\n\n"
              f"<pre>{html.escape(COMMAND.replace('ZIPURL', link))}</pre>")
    print(f"Отправлено в личный чат {chat} ({who.get('first_name', '')}): архив {len(archive) // 1024} КБ и команда, ссылка проверена")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    args = [a for a in sys.argv[1:] if a != "--update"]
    if len(args) != 2:
        sys.exit(__doc__)
    main(*args, update="--update" in sys.argv)
