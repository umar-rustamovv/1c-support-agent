"""Номер с фото, приёмка, маркировка, касса и номер из соседних сообщений."""
import asyncio
from datetime import date
from types import SimpleNamespace

import pytest

from agent import photos
from agent.fixes import Fixes, find
from agent.names import Names
from agent.onec_staff import StaffDemo
from agent.store import Store
from agent.watch import Watcher
from tests.test_bot import ALL, bot

TODAY = date(2026, 12, 27)


def solve(text):
    onec = StaffDemo()
    return Fixes(onec, Names(onec), TODAY).solve(find(text))


def keys(text):
    return [key for key, _ in solve(text).lines]


@pytest.mark.parametrize("seen,number", [
    ("3aKa3 KnneHTa SA-26/00331 OT 20.12.2026", "SA-26/00331"), ("3axaa xnneHta SB-26100186 OT 25.12.2026", "SB-26/00186"),
    ("Заказ клиента ОН-26/08644 от 07", "ON-26/08644"), ("3av.aJWIHet«a ON-2&09229 OT 20M 2026\n3aKa3 ON-26/09229 OT 20.12", "ON-26/09229"),
    ("SA-26/00324 SA-26/00327 SA-26/00329", ""), ("U Z CA R DEMO RETAIL 1 265 000", "")])
def test_order_number_on_a_photo(seen, number):
    assert photos.main_order(seen) == number


def test_note_keeps_only_number_and_error():
    note = photos.note("3aKa3 ON-26/00001 OT 20.12 AB1234567", "У пользователя недостаточно прав на исполнение операции, паспорт AB1234567")
    assert note == "[на фото: ON-26/00001; ошибка: права]"
    assert photos.note("oddiy rasm", "просто фото") == ""


def test_number_from_a_photo_goes_to_a_person():
    wish = find("[фото] shuni otmen qilib bering\n[на фото: ON-26/00001]")
    assert wish.orders == ("ON-26/00001",) and wish.photo and not wish.guess
    found = solve("[фото] shuni otmen qilib bering\n[на фото: ON-26/00001]")
    assert found.lines[0][0] == "fix_photo" and found.state != "решено"
    assert find("ON-26/00002 ni otmen qilib bering\n[на фото: ON-26/00001]").orders == ("ON-26/00002",)  # написанное важнее


def test_transfer_marking_and_cash():
    assert keys("0000-000001 shuni qabul qib bering peremesheniya") == ["mv_waits"]
    assert keys("0000-000002 shuni qabul qib bering peremesheniya") == ["mv_taken"]
    assert keys("0000-009999 shuni qabul qib bering peremesheniya") == ["no_transfer"]
    assert keys("010478000000000121abcdefgh markirovka utmayapti")[0] == "mk_sold"
    assert keys("viyemkani ochirib bering iltimos") == ["adv_take", "take_last"]


def test_number_sent_after_the_request():
    asked = "shu zakazni otmen qilib bering"
    b = bot()
    d = b._decide("ON-26/00001", [("user", asked)], 1, ALL, (asked,))
    assert d.reason.endswith("отмена")
    assert "отмена" not in b._decide("ON-26/00001", [("user", asked)], 1, ALL, ()).reason  # давно: это уже другой разговор


def test_number_of_the_day_is_only_a_question():
    d = bot()._decide("shu zakazni otmen qilib bering", [], 1, ALL, (), ("ON-26/00001 qachon keladi",))
    assert "ON-26/00001?" in d.solution and "Реализаци" not in d.solution


def test_watcher_writes_the_note_and_never_the_photo(monkeypatch):
    store = Store(":memory:")
    store.watch(5, 1, 1.0, False, "media", "[фото или голос]", "A")
    monkeypatch.setattr(photos, "look", lambda picture: "[на фото: ON-26/00001]")

    async def download(message, kind):
        return b"jpg"

    watcher = Watcher(SimpleNamespace(download_media=download), None, store, None, None, None)
    asyncio.run(watcher.look_at(SimpleNamespace(id=1, out=False, photo=True), 5))
    asyncio.run(watcher.look_at(SimpleNamespace(id=1, out=False, photo=True), 5))
    assert store.db.execute("SELECT text FROM watched").fetchone()[0] == "[фото] [на фото: ON-26/00001]"
