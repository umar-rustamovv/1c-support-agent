"""Приёмка, маркировка, касса, доступы: что ответить. 1С здесь НЕ меняется.

Советы взяты из ответов поддержки в чатах (разбор 27.12.2026), факты читаются из 1С. Не узнали случай: None, решает человек.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

_DOC = re.compile(r"(?<!\d)0000-\d{6}(?!\d)")
_CODE = re.compile(r"(?<!\d)01\d{14}21\S{6,}")
_WARE = re.compile(r"pr[iy]*[yo]*mk|priem|per[ei]me[sh]|kabul|pr[iy]hod")
_ADVICE = {  # вид: [(слова, ответ, решено ли этим)]
    "касса": (
        (r"kas+a\w* (?:\w+ )?(?:alma|ozgar|adash)\w*|bosh?ka kas+a (?:chik|turi)", "adv_kassa", True),
        (r"(?:vi?y?e?[ei]?mk|viyem|viem|vyam)\w*.{0,25}(?:och[iu]r|otmen|kaytar)", "adv_take", False),
        (r"(?:smesh|aralash|naht\w* (?:orniga|urniga)|karta\w* (?:orniga|urniga)|hato|adash).{0,40}(?:chek|kas+a|oplat|tolov|ketib|ketip|ur[iu]l)|kas+a\w* hato", "adv_check", False)),
    "доступ": (
        (r"(?:1 ?[cks]|ip)\w* .{0,20}(?:adres|s+i?lk)|(?:adres|s+i?lk)\w*.{0,30}(?:1 ?[cks]\b|kirm|ber)", "adv_address", True),
        (r"terminal.{0,40}(?:hato|oshibk).{0,60}(?:yech|ech|tush)", "adv_terminal", True),
        (r"(?:1 ?[cks]\b|programma).{0,25}(?:ishlam|kirm|ochilm|kotib|kotdi|kotvot)|ki?r[iy]?[bp] bo[ml]", "adv_enter", False),
        (r"printer.{0,60}(?:sen+ik|narh|cen+ik|knopk)|sen+ik.{0,40}(?:pech|chik)", "adv_price_tags", True)),
    "маркировка": (
        (r"mark\w*.{0,50}(?:kabul k|kabul b|olmay|skaner)|kabul.{0,20}mark", "adv_mark_add", False),),
    "приёмка": (
        (r"(?:otkaz|otka[zs]|provest|per[ei]me[sh]\w*).{0,30}(?:bolma|bomay|bomad|bulma)", "adv_transfer", False),)}


def _transfer(onec, number: str, today: date) -> tuple[str, list]:
    move = onec.transfer(number, today - timedelta(days=120))
    if move is None:
        return "вопрос", [("no_transfer", {"number": number})]
    values = {"number": number, "date": f"{move.date:%d.%m.%Y}", "source": move.source, "target": move.target, "goods": "; ".join(move.goods)}
    if not move.posted:
        return "человек", [("mv_draft", values)]
    return ("решено", [("mv_taken", values)]) if move.taken else ("человек", [("mv_waits", values)])


def _marking(onec, code: str) -> tuple[str, list]:
    code = re.sub(r"[^\x20-\x7e].*", "", code)[:27]
    places = onec.marking(code)
    if not places:
        return "человек", [("mk_none", {"code": code[:18]})]
    what, number, day = places[0]
    values = {"code": code[:18], "what": what, "number": number, "date": f"{day:%d.%m.%Y}", "all": "; ".join(f"{w} {n} {d:%d.%m.%Y}" for w, n, d in places[:4])}
    return "человек", [("mk_sold" if what == "продажа" else "mk_seen", values)]


def answer(onec, kind: str, said: str, raw: str, deals: list, today: date) -> tuple[str, list] | None:
    """(состояние, строки) или None. said: текст после fixes.plain."""
    said = re.sub(r"\s+", " ", said)
    if kind in ("приёмка", "маркировка") and (codes := _CODE.findall(raw)):
        return _marking(onec, codes[0])
    if kind == "приёмка" and (numbers := list(dict.fromkeys(_DOC.findall(raw)))):
        parts = [_transfer(onec, number, today) for number in numbers[:4]]
        order = ("решено", "вопрос", "человек")
        return max((state for state, _ in parts), key=order.index), [line for _, lines in parts for line in lines]
    if kind == "приёмка" and deals and _WARE.search(said):
        lines = []
        for deal in deals:
            taken = onec.return_taken(deal.order)
            if taken is not None:
                lines.append(("mv_return_in" if taken else "mv_return_wait", {"order": deal.order.number, "store": deal.warehouse or "?"}))
        if lines:
            return "решено" if all(key == "mv_return_in" for key, _ in lines) else "человек", lines
    for pattern, key, done in _ADVICE.get(kind, ()):
        if re.search(pattern, said):
            lines = [(key, {})]
            if key == "adv_take":
                takes = onec.cash_takes(today - timedelta(days=1))
                words = {w[:5] for w in re.findall(r"[a-z]{5,}", said)}
                near = [t for t in takes if any(w in re.sub(r"\W", "", t[0].lower()) for w in words)] or takes[:5]
                lines += [("take_last", {"list": "; ".join(f"{name} {day:%d.%m} {total:,.0f}".replace(",", " ") for name, day, total in near[:5])})] if near else []
            return "решено" if done else "человек", lines
    return None
