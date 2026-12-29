"""Имена продавцов и названия товаров: бот сам берёт их из 1С и обновляет. Прозвища в обучение/имена.txt."""
from __future__ import annotations

import logging
import re
import threading
import time
from pathlib import Path

from .config import ROOT
from .onec import OneCError
from .words import alike, latin, stems, tokens

log = logging.getLogger(__name__)

FILE = ROOT / "обучение" / "имена.txt"
FRESH, RETRY = 6 * 3600, 300  # раз в 6 часов заново, после сбоя через 5 минут
# Чехол для A55 это не A55: показываем, только если спросили именно чехол.
_ACCESSORY = re.compile(r"\b(?:chehl|chehol|zashit|stekl|plenk|plyonk|kase|kover|kabel|zaryad|adapter|remesh|derjatel)")
_UNITS = {"gb", "tb", "sht", "ta", "dona"}
_GB = re.compile(r"(?<=\d)gb$")  # в 1С «8/128GB», люди пишут «8/128»


def parse_aliases(text: str) -> dict[str, list[str]]:
    """«айфон = iphone»: слева как пишут люди, справа как в 1С."""
    found = {}
    for line in text.splitlines():
        left, sign, right = line.split("#")[0].partition("=")
        if sign and tokens(right):
            for word in left.split(","):
                if len(tokens(word)) == 1:
                    found[tokens(word)[0]] = tokens(right)
    return found


class _Index:
    """Список из 1С и указатель «слово: в каких названиях встречается»."""

    def __init__(self, names: dict[str, str]) -> None:
        self.names, self.words, self.solid, self.models = names, {}, {}, set()
        for ref, name in names.items():
            found = tokens(name)
            self.solid[ref] = "".join(found)
            # Марка и модель в 1С латиницей: samsung, a55. «Принтер» и «чехол» кириллицей, это ещё не вопрос о товаре.
            self.models |= {token for raw in re.findall(r"[^\W_]*[A-Za-z][^\W_]*", name) for token in tokens(raw)}
            for word in {_GB.sub("", part) for word in found for part in (word, *word.split("/"))} | set(found):
                self.words.setdefault(word, set()).add(ref)


class Names:
    def __init__(self, onec, path: Path = FILE) -> None:
        self.onec, self.path = onec, path
        self._lock = threading.Lock()
        self._until: dict[str, float] = {}
        self._index = {"sellers": _Index({}), "products": _Index({})}
        self._stamp, self._aliases = None, {}

    # ── списки из 1С ──
    def _list(self, what: str) -> _Index:
        with self._lock:
            if time.monotonic() >= self._until.get(what, 0.0):
                try:
                    self._index[what] = _Index(getattr(self.onec, what)())
                    self._until[what] = time.monotonic() + FRESH
                    log.info("имена из 1С, %s: %s", what, len(self._index[what].names))
                except OneCError as error:
                    log.warning("имена из 1С, %s: %s", what, error)  # работаем на прежнем списке
                    self._until[what] = time.monotonic() + RETRY
            return self._index[what]

    def sellers(self) -> dict[str, str]:
        return self._list("sellers").names

    def load(self) -> None:
        for what in self._index:
            self._list(what)

    def counts(self) -> dict[str, int]:
        """Сколько уже выучено, без обращения к 1С."""
        return {what: len(index.names) for what, index in self._index.items()}

    @property
    def aliases(self) -> dict[str, list[str]]:
        stamp = self.path.stat().st_mtime_ns if self.path.exists() else 0
        if stamp != self._stamp:
            self._aliases = parse_aliases(self.path.read_text(encoding="utf-8-sig")) if stamp else {}
            self._stamp = stamp
        return self._aliases

    def translate(self, words: list[str]) -> list[str]:
        """Прозвища заменить на то, как в 1С."""
        result = []
        for word in words:
            known = next((self.aliases[s] for s in stems(word) if s in self.aliases), None)
            result += known or [word]
        return result

    # ── продавцы ──
    def seller(self, words: list[str], fuzzy: bool = True) -> tuple[dict[str, str], set[str]]:
        """(подходящие продавцы, какие слова оказались именем). Несколько подходящих: вернутся все."""
        index = self._list("sellers")
        best: dict[str, dict[str, float]] = {}
        for word in words:
            if len(word) < 3 or any(c.isdigit() for c in word):
                continue
            hits = {stem: 1.0 for stem in stems(word) if stem in index.words}
            if not hits and fuzzy:
                hits = {part: score for part in index.words
                        if (score := max(alike(stem, part) for stem in stems(word))) >= 0.84}
            for part, score in hits.items():
                for ref in index.words[part]:
                    found = best.setdefault(ref, {})
                    found[word] = max(score, found.get(word, 0.0))
        if not best:
            return {}, set()
        most = max(len(found) for found in best.values())
        best = {ref: found for ref, found in best.items() if len(found) == most}
        top = max(sum(found.values()) for found in best.values())
        best = {ref: found for ref, found in best.items() if sum(found.values()) > top - 0.05}
        return {ref: index.names[ref] for ref in best}, {word for found in best.values() for word in found}

    # ── товары ──
    @staticmethod
    def _forms(word: str) -> list[str]:
        return [_GB.sub("", word)] if len(word) < 5 or any(c.isdigit() for c in word) else stems(word)  # «принтеры», «айфонов»

    def is_model(self, word: str) -> bool:
        """Марка или модель: samsung, a55."""
        index = self._list("products")
        return self.is_product(word) and (not index.words or any(form in index.models for form in self._forms(word)))

    def is_product(self, word: str) -> bool:
        """Слово встречается в названиях товаров: samsung, a55, 8/256, чехол."""
        if len(word) < 3 and not (re.search("[a-z]", word) and re.search(r"\d", word)):
            return False
        index = self._list("products").words
        return any(form in index for form in self._forms(word)) if index else bool(re.search("[a-z]", word) and re.search(r"\d", word))

    def products(self, words: list[str]) -> tuple[dict[str, str], list[str]]:
        """(товары, в которых есть все слова, сами эти слова). Слово, которого нет ни в одном товаре, не мешает."""
        index = self._list("products")
        found, used = set(index.names), []
        for word in dict.fromkeys(words):
            if word in _UNITS:
                continue
            hit = found & set().union(*(index.words.get(form, set()) for form in self._forms(word)))
            if not hit and len(word) >= 3 and re.search("[a-z]", word) and re.search(r"\d", word):
                hit = {ref for ref in found if word.replace("/", "") in index.solid[ref].replace("/", "")}  # «iphone15»
            if not hit and len(word) >= 5:
                hit = found & set().union(*(refs for part, refs in index.words.items() if alike(word, part) >= 0.8))
            if hit:
                found, used = hit, used + [word]
            elif any(c.isdigit() for c in word):
                return {}, used + [word]  # модель или память не нашлась: показать «почти такой» нельзя
        if used and not _ACCESSORY.search(" ".join(used)):
            found = {ref for ref in found if not _ACCESSORY.search(latin(index.names[ref]))} or found
        return ({ref: index.names[ref] for ref in found}, used) if used else ({}, [])
