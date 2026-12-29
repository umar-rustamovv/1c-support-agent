"""Архив и команда для сервера в группу, как в других проектах: python tools/send_to_server.py ID_ГРУППЫ [--look]

Отправляет сам аккаунт поддержки. Ключи и переписка в архиве зашифрованы, ключ остаётся на этом компьютере.
--look: только показать, что это за группа, ничего не отправлять.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]
from pack import KEY_FILE, pack  # noqa: E402
from telethon.tl.functions.channels import GetFullChannelRequest  # noqa: E402

from agent.config import load  # noqa: E402
from agent.telegram import Telegram, connect, make_client  # noqa: E402

COMMAND = r"""& { $ErrorActionPreference='Stop'; $z = Get-ChildItem "$env:USERPROFILE\Downloads", "$env:USERPROFILE\Desktop" -Recurse -Depth 2 -Filter 'support-bot*.zip' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime | Select-Object -Last 1; if (-not $z) { throw 'Сначала скачайте support-bot.zip из группы' }; Expand-Archive $z.FullName -DestinationPath C:\ -Force; powershell -NoProfile -ExecutionPolicy Bypass -File C:\support-bot\tools\server_install.ps1 }"""
CAPTION = "📦 Бот Support для сервера: только следит и запоминает, никому не пишет. Команда в следующем сообщении."
TEXT = f"""🖥 Установка на сервер

1. На сервере скачайте support-bot.zip из этой группы.
2. Откройте PowerShell от администратора и вставьте команду целиком.
3. Введите ключ из файла {KEY_FILE} (он на компьютере, в папке проекта, в группу его не присылать).
4. Введите телефон аккаунта поддержки и код из Telegram. В конце будет «ГОТОВО».

Обновление: тот же архив и та же команда, ключ и вход уже не спросит."""


async def main(chat_id: int, look: bool) -> None:
    cfg = load()
    client = await connect(cfg) if look else make_client(cfg)
    if not look:
        await client.connect()
    try:
        group = await client.get_entity(chat_id)
        full = await client(GetFullChannelRequest(group))
        print(f"Группа «{group.title}», участников {full.full_chat.participants_count}, "
              f"{'ОТКРЫТАЯ @' + group.username if group.username else 'закрытая'}")
        if look:
            return
        if group.username:
            raise SystemExit("Группа открытая, не отправляю")
        archive, telegram = pack(ROOT), Telegram(client, cfg)
        unread = await telegram._unread(chat_id)
        file = await client.send_file(chat_id, archive, caption=CAPTION, force_document=True)
        note = await client.send_message(chat_id, TEXT, link_preview=False)
        command = await client.send_message(chat_id, f"```\n{COMMAND}\n```", parse_mode="md", link_preview=False)
        if unread:
            await telegram._keep_unread(chat_id)
        back = await client.get_messages(chat_id, ids=[file.id, note.id, command.id])
        assert back[0].file.size == archive.stat().st_size and back[2].message.strip() == COMMAND
        print("Отправлено и прочитано обратно:", [m.id for m in back], back[0].file.name, back[0].file.size)
    finally:
        await client.disconnect()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    ids = [a for a in sys.argv[1:] if a.lstrip("-").isdigit()]
    if len(ids) != 1:
        sys.exit(__doc__)
    asyncio.run(main(int(ids[0]), "--look" in sys.argv))
