"""EPOS: выключен только на время записи и включается при любом исходе."""
from types import SimpleNamespace
from urllib.parse import unquote

import pytest
from test_doing import NEW, OLD, Base, change

from agent import epos as module
from agent.doing import NotDone, SellerChange
from agent.epos import CONSTANT, REGISTER, Epos, NoSwitch, choose, find
from agent.onec import OneCError


class Shop(Base):
    """Как в настоящей 1С: пока EPOS включён, реализация не проводится."""

    def __init__(self, stuck_on=False, stuck_off=0, needs_off=True, **kw):
        super().__init__(**kw)
        self.epos, self.needs_off, self.stuck_on, self.stuck_off, self.log = True, needs_off, stuck_on, stuck_off, []

    def get(self, entity, **kw):
        if entity == CONSTANT:
            return [{"Value": self.epos, "SurrogateKey": 0}]
        if entity == REGISTER:
            return [{"ВидОперации": "Тестовый режим", "Значение": "false", "Значение_Type": "Edm.Boolean"},
                    {"ВидОперации": "КлючДоступа", "Значение": "секрет-123", "Значение_Type": "Edm.String"}]
        if entity.startswith("Accum"):
            assert self.epos, "сверка идёт уже с включённым EPOS"
        return super().get(entity, **kw)

    def request(self, method, url, json, headers, timeout):
        if CONSTANT not in unquote(url):
            if method == "POST" and self.needs_off and self.epos and not self.deny:
                return SimpleNamespace(status_code=500, ok=False, json=lambda: {"odata.error": {"message": {"value": "Не удалось провести"}}})
            assert not (self.epos and self.needs_off) or method != "PATCH"
            return super().request(method, url, json, headers, timeout)
        if method == "PATCH":
            on = json["Value"]
            if (self.stuck_on and not on) or (on and self.stuck_off):
                self.stuck_off -= bool(on)
                return SimpleNamespace(status_code=500, ok=False)
            self.epos = on
            self.log.append(on)
        return SimpleNamespace(status_code=200, ok=True, json=lambda: {"Value": self.epos})


def run(shop, tmp_path, said=None):
    from datetime import date
    switch = Epos(shop, find(shop)[0][0], (said if said is not None else []).append, sleep=lambda _: None)
    work = SellerChange(shop, tmp_path, today=lambda: date(2026, 12, 25), sleep=lambda _: None, pause=switch.pause)
    try:
        return work.run("ON-26/09364", "Abdalimova Muslima", "Tursunova Hilola"), switch
    except NotDone as reason:
        return reason, switch


def test_epos_is_touched_only_after_a_refusal(tmp_path):
    shop = Shop(needs_off=False)
    done, _ = run(shop, tmp_path)
    assert done.changed and shop.doc["Менеджер_Key"] == NEW and shop.log == []  # обычным способом вышло

    with pytest.raises(NotDone, match="проба не прошла"):
        change(Shop(), tmp_path)  # без разрешения на EPOS: так и было 25.12.2026

    shop = Shop(deny="403")  # нет прав: EPOS тут ни при чём
    assert "нет прав" in str(run(shop, tmp_path)[0]) and shop.log == []


def test_one_short_window_and_it_is_back_on(tmp_path):
    shop, said = Shop(), []
    done, _ = run(shop, tmp_path, said)
    assert done.changed and shop.doc["Менеджер_Key"] == NEW and shop.doc["Согласован"] and shop.epos
    assert shop.log == [False, True] and [c[0] for c in shop.calls] == ["PATCH", "POST"]
    assert said[:2] == ["EPOS выключен", "EPOS включён"] and "был выключен 0.0 с" in said[2]


def test_epos_is_back_on_after_any_failure(tmp_path):
    for fail, bnpl in (({0}, True), ({0, 1}, True), ((), False)):
        shop = Shop(fail=fail, bnpl=bnpl)
        reason, switch = run(shop, tmp_path)
        assert isinstance(reason, NotDone) and shop.epos and not switch.left_off and shop.doc["Менеджер_Key"] == OLD
    shop = Shop()
    with pytest.raises(KeyboardInterrupt), Epos(shop, find(shop)[0][0], lambda _: None).pause():
        assert not shop.epos
        raise KeyboardInterrupt
    assert shop.epos


def test_nothing_happens_if_epos_cannot_be_switched_off(tmp_path):
    shop = Shop(stuck_on=True)
    with pytest.raises(NoSwitch, match="не смог выключить EPOS"):
        run(shop, tmp_path)
    assert shop.epos and shop.calls == []


def test_switching_on_is_retried_and_failure_is_loud(tmp_path):
    shop, said = Shop(stuck_off=3), []
    assert run(shop, tmp_path, said)[0].changed and shop.epos
    shop, said = Shop(stuck_off=10 ** 6), []
    switch = Epos(shop, find(shop)[0][0], said.append, sleep=lambda _: None)
    with switch.pause():
        pass
    assert switch.left_off and "Включите руками" in said[-1]
    shop.stuck_off = 0
    assert switch.turn_on() and not switch.left_off and shop.epos


def test_already_off_is_not_ours():
    shop = Shop()
    shop.epos = False
    with Epos(shop, find(shop)[0][0], print).pause():
        pass
    assert shop.log == [] and not shop.epos


def test_human_chooses_and_secrets_are_not_shown():
    said, (switches, others) = [], find(Shop())
    assert choose(switches[:1], others, ask=None).address == f"{CONSTANT}(0)"  # один: спрашивать нечего
    assert choose(switches, others, ask=lambda _: "2", say=said.append).title == "Настройки EPOS: Тестовый режим"
    assert "секрет" not in "".join(said) and "КлючДоступа" in "".join(said)
    assert switches[1].address == f"{REGISTER}(ВидОперации='Тестовый режим')" and switches[1].body(True) == {"Значение": "true"}
    for answer in ("", "0", "3", "да"):
        with pytest.raises(NoSwitch):
            choose(switches, others, ask=lambda _: answer, say=said.append)

    def closed(*_, **__):
        raise OneCError("нет прав (401)")
    with pytest.raises(NoSwitch, match="401"):
        find(SimpleNamespace(get=closed))
    assert module.TRIES > 3
