# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Text normalisation shared by the reader, the matcher and the indexes, and Italian number parsing."""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation
from functools import lru_cache

_MAP = str.maketrans(
    {"×": "x", "✕": "x", "∅": "ø", "Ø": "ø", "⌀": "ø", "”": '"', "“": '"', "″": '"', "’": "'", "‘": "'", "′": "'",
     "–": "-", "—": "-", "−": "-", "‑": "-", "\u00a0": " ", "\u202f": " ", "\u2009": " ", "\ufffd": " ", "º": "°"}
)  # fmt: skip
_ZERO_WIDTH = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\u00ad]")


def strip_invisible(text: str) -> str:
    """Zero-width and direction-override characters are a way to hide text from a person: they never reach a rule."""
    return _ZERO_WIDTH.sub("", text)


@lru_cache(maxsize=20_000)
def norm(text: str) -> str:
    """Lower case, no accents (but ø stays), plain quotes and dashes, decimal comma to dot, single spaces."""
    t = strip_invisible(text).translate(_MAP).lower()
    t = unicodedata.normalize("NFKC", t)
    t = "".join(c for c in unicodedata.normalize("NFD", t) if not unicodedata.combining(c))
    t = re.sub(r"(?<=\d),(?=\d)", ".", t)
    t = re.sub(r"\bdiam(?:etro|\.)?\s*(?=ø|\d)", "ø", t).replace("øø", "ø")
    return re.sub(r"\s+", " ", t).strip()


TOKEN = re.compile(r"\d+(?:\.\d+)?|\d+/\d+|[a-zø]+(?:\+[a-z])?")


def tokens(text: str) -> list[str]:
    """Letters and numbers apart ('m8x40' -> m 8 x 40): a typo in the spacing then costs nothing."""
    return [t for t in TOKEN.findall(norm(text)) if t != "x"]


def compact(code: str) -> str:
    """A code without separators or case, for exact comparison: 'VTE-08040-8Z' == 'vte 08040 8z'."""
    return re.sub(r"[^a-z0-9]", "", norm(code).replace("ø", ""))


_NUM = re.compile(r"^\d{1,3}(?:[.' ]\d{3})+(?:,\d+)?$|^\d+(?:,\d+)?$|^\d+\.\d+$")


def parse_number(text: str) -> Decimal | None:
    """Italian number: 1.000 = 1000, 1.000,50 = 1000.50, 2,5 = 2.5, 2.5 = 2.5 (a dot not followed by three digits)."""
    t = strip_invisible(text).translate(_MAP).strip()
    if not _NUM.match(t):
        return None
    if "," in t:
        t = re.sub(r"[.' ]", "", t).replace(",", ".")
    elif re.match(r"^[1-9]\d{0,2}(?:[.' ]\d{3})+$", t):
        t = re.sub(r"[.' ]", "", t)
    try:
        return Decimal(t)
    except InvalidOperation:  # pragma: no cover - the pattern above admits only digits and one dot
        return None


def doubtful_number(text: str) -> bool:
    """ "01.000" is written by no one who counts; "1,000": one piece with three decimals, as a company system prints it, or a thousand, as English does? Nobody can tell."""
    return bool(re.search(r"(?<![\d.,])[1-9]\d{0,2},\d{3}(?![\d.,])|(?<![\w.,/-])0\d{1,2}[.,]\d{3}(?!\d)", text))


WORDS = {
    "un": 1, "uno": 1, "una": 1, "due": 2, "tre": 3, "quattro": 4, "cinque": 5, "sei": 6, "sette": 7, "otto": 8, "nove": 9, "dieci": 10,
    "dodici": 12, "quindici": 15, "venti": 20, "venticinque": 25, "trenta": 30, "quaranta": 40, "cinquanta": 50, "cento": 100,
    "duecento": 200, "trecento": 300, "cinquecento": 500, "mille": 1000, "duemila": 2000,
}  # fmt: skip


def edit_distance(a: str, b: str, limit: int = 3) -> int:
    """Damerau-Levenshtein (adjacent swaps count one), cut off above ``limit``."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev2: list[int] = []
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            v = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                v = min(v, prev2[j - 2] + 1)
            cur.append(v)
        if min(cur) > limit:
            return limit + 1
        prev2, prev = prev, cur
    return min(prev[-1], limit + 1)
