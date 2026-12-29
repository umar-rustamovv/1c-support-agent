"""Смена продавца в 1С на выдуманной базе: сделано, отказано, возвращено."""
import json
from datetime import date
from types import SimpleNamespace
from urllib.parse import unquote

import pytest

from agent.config import load
from agent.doing import NotDone, SellerChange, save_login, writer, writer_once
from agent.onec import OneCError

OLD, NEW = "ref-hilola", "ref-muslima"


class Base:
    """1С с одной реализацией и рассрочкой. bnpl: рассрочка сама берёт продавца при проведении."""
    base = "https://1c.example/odata/"

    def __init__(self, bnpl=True, deny="", fail=(), month="2026-12", spoil=False):
        """fail: какие по счёту проведения не проходят, 0 это проба без изменений."""
        self.doc = {"Ref_Key": "s1", "Number": "0000-016864", "Date": f"{month}-24T12:01:30", "DataVersion": "v1", "Posted": True,
                    "DeletionMark": False, "Согласован": True, "Менеджер_Key": OLD, "СуммаДокумента": 100, "Товары": [{"LineNumber": "1"}]}
        self.moves = [{"Recorder_Type": f"Document_{kind}", "Period": period, "Количество": 1, "СуммаВыручки": total, "Менеджер_Key": OLD}
                      for kind, period, total in (("Реализация", "2026-12-24", 297), ("BNPL", "2026-12-24", -81), ("BNPL", "2027-01-01", 81))]
        self.moves.append({**self.moves[0], "Количество": 0, "СуммаВыручки": 0, "РасчетСебестоимости": True})  # проведение её не меняет
        self.bnpl, self.deny, self.fail, self.spoil, self.calls, self.session, self.posts = bnpl, deny, fail, spoil, [], self, 0

    def deal(self, number):
        return SimpleNamespace(order=SimpleNamespace(ref="o1")) if number == "ON-26/09364" else None

    def sellers(self):
        return {OLD: "Tursunova Hilola", NEW: "Abdalimova Muslima", "x": "Тёзка", "y": "Тёзка"}

    def get(self, entity, **_):
        return [dict(self.doc)] if entity.startswith("Document_") else [dict(m) for m in self.moves]

    def request(self, method, url, json, headers, timeout):
        self.calls.append((method, unquote(url).split(")")[-1], json))
        if self.deny:
            return SimpleNamespace(status_code=int(self.deny), ok=False, json=lambda: {"odata.error": {"message": {"value": "Нарушение прав доступа!"}}})
        if method == "PATCH":
            assert list(json) == ["Менеджер_Key"]  # меняем одно поле и ничего больше
            self.doc["Менеджер_Key"], self.doc["DataVersion"] = json["Менеджер_Key"], "v2"
            self.doc["Согласован"] = False  # как в настоящей 1С: запись без проведения сбрасывает
            return SimpleNamespace(status_code=200, ok=True)
        self.posts += 1
        if self.posts - 1 in self.fail:
            return SimpleNamespace(status_code=500, ok=False, json=lambda: {"odata.error": {"message": {"value": "Период закрыт"}}})
        self.doc["Согласован"] = True
        for move in self.moves:
            if (self.bnpl or "BNPL" not in move["Recorder_Type"]) and not move.get("РасчетСебестоимости"):
                move["Менеджер_Key"] = self.doc["Менеджер_Key"]
        if self.spoil:
            self.doc["СуммаДокумента"] = 99 if self.doc["Менеджер_Key"] == NEW else 100
        return SimpleNamespace(status_code=200, ok=True)


def change(base, tmp_path, name="Abdalimova Muslima", order="ON-26/09364", old="Tursunova Hilola"):
    return SellerChange(base, tmp_path, today=lambda: date(2026, 12, 25), sleep=lambda _: None).run(order, name, old)


def test_seller_is_changed_everywhere(tmp_path):
    base = Base()
    done = change(base, tmp_path)
    assert done.changed and (done.sale, done.old, done.new, done.moves) == ("0000-016864", "Tursunova Hilola", "Abdalimova Muslima", 4)
    assert {m["Менеджер_Key"] for m in base.moves if not m.get("РасчетСебестоимости")} == {NEW}
    assert [c[0] for c in base.calls] == ["POST", "PATCH", "POST"] and base.calls[0][1] == base.calls[2][1] == "/Post?PostingModeOperational=false"
    saved = json.loads((tmp_path / done.copy).read_text(encoding="utf-8"))
    assert saved["реализация"]["Менеджер_Key"] == OLD and len(saved["движения"]) == 4
    assert base.doc["Согласован"] and not change(base, tmp_path).changed and len(base.calls) == 3  # второй раз ничего не пишет


def test_cost_row_of_the_old_seller_is_not_a_reason_to_undo(tmp_path):
    """25.12.2026: замена удалась, а программа отменила её из-за строки себестоимости."""
    base = Base()
    assert change(base, tmp_path).changed and base.doc["Менеджер_Key"] == NEW
    assert [m["Менеджер_Key"] for m in base.moves] == [NEW, NEW, NEW, OLD] and base.moves[-1]["РасчетСебестоимости"]


@pytest.mark.parametrize("base, text", [
    (Base(bnpl=False), "остался в движениях: BNPL 2"), (Base(fail={1}), "Период закрыт"), (Base(spoil=True), "другие поля: СуммаДокумента")])
def test_anything_wrong_is_returned(tmp_path, base, text):
    with pytest.raises(NotDone, match=text) as error:
        change(base, tmp_path)
    assert "1С как была" in str(error.value)
    assert base.doc["Менеджер_Key"] == OLD and {m["Менеджер_Key"] for m in base.moves} == {OLD}


def test_nothing_is_touched_if_the_document_cannot_be_posted(tmp_path):
    """Так было с ON-26/09364: теперь отказ виден до первой записи."""
    base = Base(fail={0, 1, 2})
    before = dict(base.doc)
    with pytest.raises(NotDone, match="проба не прошла.*Период закрыт.*Продавца не менял"):
        change(base, tmp_path)
    assert base.doc == before and [c[0] for c in base.calls] == ["POST"]


def test_what_did_not_return_is_named(tmp_path):
    with pytest.raises(NotDone, match="Продавец и продажи прежние, но сбились поля: Согласован.*Провести"):
        change(Base(fail={1, 2}), tmp_path)
    with pytest.raises(NotDone, match="ВНИМАНИЕ"):
        change(Base(fail={2}, bnpl=False), tmp_path)  # продажи уже у нового, а вернуть провести не дали


@pytest.mark.parametrize("code", ["401", "403", "500"])
def test_no_rights(tmp_path, code):
    base = Base(deny=code)
    with pytest.raises(NotDone, match="нет прав.*1С не изменена"):
        change(base, tmp_path)
    assert len(base.calls) == 1  # отказали: больше не пробует


@pytest.mark.parametrize("base, args, text", [
    (Base(month="2026-11"), {}, "прошлый месяц"), (Base(), {"name": "Тёзка"}, "ровно один"), (Base(), {"name": "Никто"}, "ровно один"),
    (Base(), {"order": "ON-26/1"}, "не найден"), (Base(), {"old": "Другой"}, "ожидали")])
def test_not_touched_when_unsure(tmp_path, base, args, text):
    with pytest.raises(NotDone, match=text):
        change(base, tmp_path, **args)
    assert base.calls == []


def test_writing_login_is_checked_and_kept_encrypted(tmp_path, monkeypatch):
    cfg = load({"ONEC_ODATA_URL": "https://1c.example/odata", "ONEC_ODATA_USER": "odata_user", "ONEC_ODATA_PASSWORD": "a"})
    path, good = tmp_path / "1c.bin", []

    def sellers(self):
        if not good:
            raise OneCError("неверный пароль или нет прав (401)")
        return {"1": "А"}
    monkeypatch.setattr("agent.onec_staff.StaffOneC.sellers", sellers)
    monkeypatch.setattr("agent.onec_staff.StaffOneC.get", lambda self, entity, **_: [{"Value": True, "SurrogateKey": 0}] if entity.startswith("Constant") else [])
    with pytest.raises(NotDone, match="login1c.bat"):
        writer(cfg, path)  # логин отчётов для записи не берём
    typed = {"ask": lambda _: "odata_user", "hidden": lambda _: "тайна-1", "path": path}
    with pytest.raises(OneCError):
        save_login(cfg, **typed)
    assert not path.exists()  # неверный пароль не сохраняем
    good.append(1)
    said = save_login(cfg, **typed)
    assert "odata_user" in said and "включён" in said and "тайна" not in said
    assert "тайна-1".encode() not in path.read_bytes() and b"odata_user" not in path.read_bytes()
    assert writer(cfg, path).session.auth == (b"odata_user", "тайна-1".encode())
    path.write_bytes(b"broken")
    with pytest.raises(NotDone, match="login1c.bat"):
        writer(cfg, path)


def test_approval_lost_earlier_comes_back(tmp_path):
    base = Base()
    base.doc["Согласован"] = False  # след прежней неудачной попытки
    assert change(base, tmp_path).changed and base.doc["Согласован"] and base.doc["Менеджер_Key"] == NEW


def test_one_time_login_is_typed_and_not_kept():
    cfg = load({"ONEC_ODATA_URL": "https://1c.example/odata"})
    onec = writer_once(cfg, ask=lambda _: " Умар ", hidden=lambda _: "тайна")
    assert onec.session.auth == ("Умар".encode(), "тайна".encode()) and "тайна" not in repr(cfg) + repr(onec)
    with pytest.raises(NotDone, match="1С не изменена"):
        writer_once(cfg, ask=lambda _: "Умар", hidden=lambda _: "")
