# 1C Support Agent

**A Telegram support assistant that understands staff questions in Russian and Uzbek, looks up the answer in 1C:Enterprise and replies in the same language. Rule-based, with no external AI service.**

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![Telethon](https://img.shields.io/badge/Telethon-Telegram%20client-26A5E4?logo=telegram&logoColor=white)
![1C:Enterprise](https://img.shields.io/badge/1C:Enterprise-OData%20read--only-FFCC00)
![pytest](https://img.shields.io/badge/pytest-covered-0A9EDC?logo=pytest&logoColor=white)

> **中文简介：** Telegram 内部支持助手：理解俄语和乌兹别克语提问，在 1C:Enterprise（ERP 系统）中查询数据并用同一语言回答。基于规则实现，不使用外部 AI 服务，数据不外传。

## Overview

Sales staff ask support the same things all day: how much did I sell, was this order posted, what is the client's debt? This agent recognises the question, checks the person's rights, reads the ERP and answers. Numbers always come directly from the ERP, so the agent cannot make them up. When it is not sure, it calls a human.

> **Status:** prototype. It was developed and tested on demo data.

## How a message is processed

1. Wait a few seconds, because people split one thought into several messages.
2. Stay silent if a human has just answered in this chat.
3. Extract the order number, seller, product and date, then compare the rest with example phrases.
4. Fill in missing details from the previous message ("and yesterday?").
5. Check access rights by account id, never by what the person claims.
6. Read the ERP and answer in Russian or Uzbek (Latin or Cyrillic), or send a draft to a human.

## Features

- Language understanding without a neural network: stemming, transliteration between scripts, typo tolerance.
- Rate limits, reply pauses and a guard that keeps personal data out of the logs.
- Drafts mode, so people can approve answers before the agent works alone.
- Demo mode with an in-memory ERP.

## Getting started

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt -r requirements-dev.txt
.venv\Scripts\python -m pytest
demo.bat                    # talk to the agent in the console, no Telegram or ERP needed
```

## Note

Server addresses, logins, ids and names in this repository are examples. Real settings live in `.env`, which is not published.
