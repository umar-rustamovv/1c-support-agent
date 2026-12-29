"""python -m agent login | check | run | chat [--demo] [--client] | seller НОМЕР_ЗАКАЗА "Новый" ["Прежний"] [--login] [--epos] | login1c
| return НОМЕР [IMEI ...] [--delivery] | cancel НОМЕР [СУММА] | move ОТКУДА КУДА [СУММА] | nodelivery НОМЕР: показать, что было бы сделано. Запись только с --do (return ... --do --goods: принять товар) """
from __future__ import annotations

import asyncio
import logging
import logging.handlers
import signal
import sqlite3
import sys
import time
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from . import clock
from .config import DATA, KNOWLEDGE, ROOT, Config, ConfigError, load
from .knowledge import Knowledge
from .onec import DemoOneC, NoOneC, OneCError
from .onec_staff import PURCHASES, StaffDemo, StaffOneC
from .staff import RIGHTS, Person, Staff
from .store import Store


def _logging() -> None:
    folder = ROOT / "logs"
    folder.mkdir(exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(folder / "agent.log", maxBytes=2_000_000, backupCount=3,
                                                   encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler, logging.StreamHandler()],
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for one in logging.getLogger().handlers:
        one.formatter.converter = lambda ts: clock.at(ts).timetuple()
    for noisy in ("telethon",):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _only_one():
    """Два запущенных агента отвечали бы дважды и могли бы испортить вход."""
    import msvcrt
    DATA.mkdir(exist_ok=True)
    lock = open(DATA / "agent.lock", "w")
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        raise ConfigError("Агент уже запущен на этом компьютере") from None
    return lock


async def _run(cfg: Config) -> None:
    from .bot import Bot
    from .dialog import Dialogs
    from .telegram import Telegram, connect, kind_and_text
    from .watch import Watcher

    onec = StaffOneC(cfg.odata_url, cfg.odata_user, cfg.odata_password) if cfg.odata_url else NoOneC()
    store = Store(DATA / "agent.db")
    telegram = Telegram(await connect(cfg), cfg)
    if cfg.only_watch:  # у бота своя пустая память: раздумья не меняют состояние чатов
        bot = Bot(onec, Store(":memory:"), Knowledge(KNOWLEDGE))
        work = Watcher(telegram.client, cfg, store, bot, telegram._accepts, kind_and_text).run()
    else:
        work = telegram.run(Dialogs(cfg, store, Bot(onec, store, Knowledge(KNOWLEDGE)), telegram, Staff()))

    async def purge():
        while True:
            store.purge(cfg.keep_days)
            await asyncio.sleep(86400)

    cleaner = asyncio.create_task(purge())
    try:
        await work
    finally:
        cleaner.cancel()
        await telegram.client.disconnect()
        store.close()


async def _check(cfg: Config) -> bool:
    """Проверяет всё по очереди, никому ничего не пишет."""
    from .understand import Understanding
    from .telegram import WrongAccount, connect

    ok = True

    def line(good: bool, text: str) -> None:
        nonlocal ok
        ok &= good
        print(("[OK]  " if good else "[НЕТ] ") + text)

    knowledge = Knowledge(KNOWLEDGE)
    line(knowledge.ready > 0, f"Знания: ответов {knowledge.ready}, без ответа {knowledge.empty}")

    mind = Understanding(None, knowledge)
    mind.refresh()
    line(bool(mind.examples) and not mind.errors, f"Обучение: примеров фраз {mind.examples}")
    for error in mind.errors:
        line(False, error)

    staff = Staff()
    line(bool(staff.people()) and not staff.errors, f"Сотрудники: в списке {len(staff.people())}")
    for error in staff.errors:
        line(False, f"сотрудники.txt, {error}")

    try:
        onec = StaffOneC(cfg.odata_url, cfg.odata_user, cfg.odata_password)
        order = onec.latest_order()
        if order is None:
            raise OneCError("не нашлось ни одного проведённого заказа")
        card = None

        def read_card():
            nonlocal card
            card = onec.card(order.number)
            return card

        def part(name):
            if card is None or getattr(card, name) is None:
                raise OneCError("не прочитано, нужны права на этот вид документов")
            return getattr(card, name)

        def read_stock():
            return onec.stock(dict(list(onec.products().items())[:20])) is not None

        week = clock.today() - timedelta(days=6)
        for title, read in (("имена продавцов", lambda: len(onec.sellers())),
                            ("названия товаров", lambda: len(onec.products())),
                            ("продажи за неделю", lambda: len(onec.sales(week, clock.today()))),
                            ("карточка заказа", read_card),
                            ("реализации заказа", lambda: part("shipments")),
                            ("эквайринг заказа", lambda: part("acquiring")),
                            ("остатки склада", read_stock),
                            ("закупки", lambda: onec.get(PURCHASES, select="Ref_Key,Number", top=1)),
                            ("курс USD", lambda: onec.usd_rate(clock.today())),
                            ("заказы клиента", lambda: onec.orders_of(order.client_key)),
                            ("долг", lambda: onec.debt(order, clock.today())),
                            ("оплаты", lambda: onec.payments(order)),
                            ("телефон клиента (нужен, только если пишут клиенты)", lambda: onec.phones(order.client_key))):
            start = time.perf_counter()
            try:
                result = read()
                seconds = time.perf_counter() - start
                found = result if type(result) is int and result else "есть" if result else "пусто"
                line(True, f"1С, {title}: {found}, {seconds:.1f} с")
            except OneCError as error:
                line(False, f"1С, {title}: {error}")
    except (OneCError, KeyError, ValueError) as error:
        line(False, f"1С: {error}")

    try:
        client = await connect(cfg)
        await client.disconnect()
        line(True, f"Telegram: вход выполнен, аккаунт {cfg.tg_account_id}")
    except (ConfigError, WrongAccount, OSError) as error:
        line(False, f"Telegram: {error}")
    return ok


async def _chat(cfg: Config, demo: bool, client: bool) -> None:
    """Разговор с ботом в окне, без Telegram. --demo: выдуманные данные вместо 1С."""
    from .bot import Bot

    onec = StaffDemo() if demo else StaffOneC(cfg.odata_url, cfg.odata_user, cfg.odata_password)
    person = None if client else Person(1, "Акмал Каримов", frozenset(RIGHTS))
    store = Store(":memory:")
    if demo:
        store.update_chat(1, phone=DemoOneC.PHONE)
        print("Демо, данные выдуманы. Продавцы Каримов Акмал, Shahzod Yusupov, Рахимова Нилуфар и Дилноза.\n"
              "Товары A55, iPhone 15 Pro, Redmi Note 13. Заказы ON-26/00001 и ON-26/00002. Поставщик Tech Trade.")
    bot, history = Bot(onec, store, Knowledge(KNOWLEDGE)), []
    print(f"Пишите как {'клиент' if client else 'сотрудник'}. Пустая строка: выход.")
    while question := (await asyncio.to_thread(input, "\nВы: ")).strip():
        d = await bot.decide(question, history, 1, person)
        history.append(("user", question))
        if d.text:
            history.append(("assistant", d.text))
            print(f"Бот: {d.text}")
        if d.action != "reply":
            print(f"({'позвал бы человека' if d.action == 'human' else 'промолчал бы'}: {d.reason})")


def _in_1c(cfg: Config, flags: set[str], number: str, work) -> int:
    """Одна запись в 1С по команде человека: вход, запасное выключение EPOS, журнал. work(onec, pause) -> (событие, что сделано, копия)."""
    from .doing import NotDone, writer, writer_once
    from .epos import Epos, NoSwitch, choose, find
    once, epos = "--login" in flags, []
    store = Store(DATA / "agent.db")

    def note(event: str, text: str) -> None:
        store.log(0, event, reply=text, topic="заказы", note="разовый вход" if once else "логин бота")

    def tell(text: str) -> None:
        try:  # журнал занят или окно закрыто: это не повод оставить EPOS выключенным
            print(f"{clock.now():%H:%M:%S} {text}", flush=True)
            store.log(0, "EPOS", reply=text, topic="заказы")
        except (OSError, sqlite3.Error):
            pass

    try:
        onec = (writer_once if once else writer)(cfg)

        def without_epos():
            if not epos:
                epos.append(Epos(onec, choose(*find(onec)), tell))
            signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C не должен оставить EPOS выключенным
            return epos[0].pause()

        print("Работаю, не закрывайте это окно.")
        event, text, copy = work(onec, without_epos if "--epos" in flags else None)
    except (NotDone, NoSwitch, OneCError) as reason:
        note("1С: не сделано", f"{number}: {reason}")
        print("НЕ СДЕЛАНО:", reason)
        return 1
    finally:
        if epos and epos[0].left_off:
            epos[0].turn_on()
    note(event, f"{text}, копия {copy}" if copy else text)
    print("Сделано:" if event == "1С изменена" else "Менять нечего:", text)
    return 0


def _amend(cfg: Config, flags: set[str], command: str, names: list[str]) -> int:
    """move и nodelivery. Без --do только показывают, что поменялось бы: читает логин отчётов, у него прав на запись нет."""
    from .doing import NotDone, Undoing
    from .fixes import Fixes
    money = lambda value: Fixes._sum(Decimal(str(value)))
    try:
        total = Decimal(names[2].replace(" ", "").replace(",", ".")) if len(names) > 2 else None
    except InvalidOperation:
        print("Сумму пишите числом, например 250000")
        return 2
    if "--do" not in flags:
        undo = Undoing(StaffOneC(cfg.odata_url, cfg.odata_user, cfg.odata_password))
        print("ТОЛЬКО ПОКАЗЫВАЮ, 1С не меняю.")
        try:
            plan = undo.move_plan(names[0], names[1], total) if command == "move" else undo.ride_plan(names[0])
        except NotDone as reason:
            print("Пока не сделать:", reason)
            return 1
        for _, before, change in plan:
            head = f"№{str(before['Number']).strip()} от {str(before['Date'])[:10]}"
            if command == "move":
                parts = change["РасшифровкаПлатежа"]
                print(f"  платёж {head} на {money(before['СуммаДокумента'])}: {money(parts[-1]['Сумма'])} перейдёт с {names[0]} на {names[1]}"
                      + (f", {money(parts[0]['Сумма'])} останется" if len(parts) > 1 else ""))
            else:
                stages = change["ЭтапыГрафикаОплаты"]
                print(f"  {head}: сумма {money(before['СуммаДокумента'])} → {money(change['СуммаДокумента'])}, платежей в графике {len(stages)}, первый {money(stages[0]['СуммаПлатежа'])}")
        return 0
    if input(f"Будет ЗАПИСЬ в 1С по заказу {names[0]}. Напишите номер заказа ещё раз: ").strip() != names[0]:
        print("Номер не совпал, ничего не делаю.")
        return 1

    def work(onec, pause):
        undo = Undoing(onec, pause=pause)
        made = undo.move(names[0], names[1], total) if command == "move" else undo.no_ride(names[0])
        return "1С изменена", f"{made.order}: {made.what}, документы {made.number}", made.copy

    return _in_1c(cfg, flags, names[0], work)


def _undo(cfg: Config, flags: set[str], command: str, number: str, amount: str = "", *more: str) -> int:
    """return и cancel. Без --do только показывают, что было бы сделано: читает логин отчётов, у него прав на запись нет."""
    from .doing import FIELD, NotDone, Undoing
    from .fixes import Fixes, find
    from .names import Names
    from .onec_staff import ITEMS
    delivery, imeis = "--delivery" in flags, []
    if command == "return" and amount:  # после номера заказа идут IMEI: вернуть только эти штуки
        imeis, amount = [amount, *more], ""
    if "--do" not in flags:
        onec = StaffOneC(cfg.odata_url, cfg.odata_user, cfg.odata_password)
        wish = find(f"{number} {amount} tolovni otmen qilib bering" if amount else
                    f"{number} {' '.join(imeis)} shuni vozvrat qilib bering" if imeis else f"{number} shuni otmen qilib bering")
        if wish is None:
            print("Не понял номер заказа. Пример: ON-26/00001")
            return 2
        print(f"ТОЛЬКО ПОКАЗЫВАЮ, 1С не меняю.\n{Fixes(onec, Names(onec), clock.today()).solve(wish).text('ru')}")
        if command == "return":
            try:
                sale, made = Undoing(onec).plan(number, delivery, imeis)
            except NotDone as reason:
                print("Возврат пока не собрать:", reason)
                return 1
            names = onec.names(ITEMS, [line["Номенклатура_Key"] for line in made["Товары"]])
            money = lambda value: Fixes._sum(Decimal(str(value)))
            print(f"\nВозврат на {money(made['СуммаДокумента'])} по реализации №{str(sale['Number']).strip()}:")
            for line in made["Товары"]:
                print(f"  {names.get(line['Номенклатура_Key'], '?')}: {line['Количество']:g} шт., {money(line['СуммаСНДС'])}")
            print(f"  IMEI: {', '.join(row['Имей'] for row in made['ИмейКоды']) or 'нет'}; маркировок: {len(made['Маркировки'])}")
            print(f"  минус в продажах ляжет на: {onec.sellers().get(sale[FIELD], '?')}")
            for part in made["РасшифровкаПлатежа"]:
                print(f"  {'гасит долг по заказу' if part['Заказ'] else 'остаётся за клиентом, уже оплачено'}: {money(part['Сумма'])}")
        return 0
    try:
        total = Decimal(amount.replace(" ", "").replace(",", ".")) if amount else None
    except InvalidOperation:
        print("Сумму пишите числом, например 250000")
        return 2
    if input(f"Будет ЗАПИСЬ в 1С по заказу {number}. Напишите номер заказа ещё раз: ").strip() != number:
        print("Номер не совпал, ничего не делаю.")
        return 1

    def work(onec, pause):
        undo = Undoing(onec, pause=pause)
        made = undo.call_off(number, total) if command == "cancel" else undo.accept(number) if "--goods" in flags else undo.goods_back(number, delivery, imeis)
        return "1С изменена", f"{made.order}: {made.what} №{made.number}", made.copy

    return _in_1c(cfg, flags, number, work)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(encoding="utf-8", errors="replace")
    command, flags = (sys.argv[1] if len(sys.argv) > 1 else "run"), set(sys.argv[2:])
    from .telegram import WrongAccount, login
    try:
        cfg = load()
        if command == "login":
            print("Готово, вошли как:", asyncio.run(login(cfg)))
        elif command == "login1c":
            from .doing import NotDone, save_login
            print("Вход в 1С для смены продавца. Пароль сохранится зашифрованным, только на этом компьютере.")
            try:
                print("Готово, сохранил:", save_login(cfg))
            except NotDone as reason:
                print("НЕ СОХРАНИЛ:", reason)
                return 1
        elif command == "check":
            return 0 if asyncio.run(_check(cfg)) else 1
        elif command == "chat":
            asyncio.run(_chat(cfg, "--demo" in flags, "--client" in flags))
        elif command == "seller" and len(names := [a for a in sys.argv[2:] if not a.startswith("--")]) in (2, 3):
            print(f"Заказ {names[0]}: меняю продавца на {names[1]}. Остальное в 1С не трогаю.")

            def seller(onec, pause):
                from .doing import SellerChange
                done = SellerChange(onec, pause=pause).run(*names)
                if not done.changed:
                    return "1С: уже так", f"{done.order}: в реализации №{done.sale} уже {done.new}, менять нечего", done.copy
                return "1С изменена", f"{done.order}: реализация №{done.sale}, {done.old} → {done.new}, движений {done.moves}", done.copy

            return _in_1c(cfg, flags, names[0], seller)
        elif command in ("return", "cancel") and (names := [a for a in sys.argv[2:] if not a.startswith("--")]):
            return _undo(cfg, flags, command, *(names if command == "return" else names[:2]))
        elif command in ("move", "nodelivery") and len(names := [a for a in sys.argv[2:] if not a.startswith("--")]) in ((2, 3) if command == "move" else (1,)):
            return _amend(cfg, flags, command, names)
        elif command == "run":
            _logging()
            try:
                lock = _only_one()
                asyncio.run(_run(cfg))
                lock.close()
            except Exception as error:  # на сервере окна нет: причина должна остаться в журнале
                logging.error("остановился: %s", error, exc_info=not isinstance(error, (ConfigError, OneCError, WrongAccount)))
                return 1
        else:
            print(__doc__)
            return 2
    except (ConfigError, OneCError, WrongAccount) as error:
        print("ОШИБКА:", error)
        return 1
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
