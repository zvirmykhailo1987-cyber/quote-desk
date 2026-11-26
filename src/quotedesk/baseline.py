# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""What a careful developer would build in a day, as the thing to beat: regular expressions for lines and quantities, catalogue codes,
BM25 for the item, and abstention whenever the numbers of the line are not in the item, two items score alike, or the unit does not
convert. Its one parameter (the margin) was chosen on the development set. It shares the tokeniser, the parser of e-mails and BM25
with the product, so it starts from the same text."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from quotedesk.catalogue import Catalogue, Item
from quotedesk.mailparse import ATTACHMENT, BODY, FORWARDED, parse
from quotedesk.retrieval import BM25
from quotedesk.textnorm import compact, norm, parse_number, tokens

NUM = r"\d{1,3}(?:\.\d{3})+|\d+(?:,\d+)?"
UNITS = [("CF", r"conf\w*\.?|cf\b|scatol\w*"), ("ROT", r"rotol\w*|bobin\w*|matass\w*"), ("PA", r"pai[ao]\b"), ("M", r"metri|mt\b|m\b"), ("PZ", r"pz\.?|pezzi|nr\b|cad\w*"), ("KG", r"kg\b"), ("L", r"litri|lt\b"), ("DZ", r"dozzin\w*")]  # fmt: skip
_U = "|".join(f"(?P<{n}>{r})" for n, r in UNITS)
_MASK = re.compile(
    r"\bm ?\d+(?:[.,]\d+)? ?x ?\d+(?:[.,]\d+)?|\d+(?:[.,]\d+)?(?: ?x ?\d+(?:[.,]\d+)?)+|ø ?\d+(?:[.,]\d+)?|\b(?:din|uni|iso) ?\d+|\b\d+/\d+\b|\b(?:8[.,]8|10[.,]9|12[.,]9)\b|\bm\d+\b|\b6[0-3]\d\d\b|\bdn ?\d+|\btg\.? ?\d+|\btaglia ?\d+|\bvg ?\d+|\b[a-z]{2,4}[- ]?\d{3,}[\w-]*|\d{2}/\d{2}/\d{4}|\d{3}\.\d{5}",
    re.I,
)
_OTHER = re.compile(
    r"conferm\w+ (?:l'|il )?ordine|\bordin(?:iamo|e n)|newsletter|fattur|sollecit|assente|reclam|curriculum|\bddt\b|nota di credito|certificat|\breso\b"
)
_NOT_LINE = re.compile(r"\btel\b|\bvia |consegna|entro|p\.? ?iva|@|^(?:da|inviato|oggetto|a) ?:")
_FLAG = re.compile(
    r"\bcirca\b|\boppure\b|\bnon\b|\banzi\b|\binvece\b|\bo\b \d|\bper (?:ogni|ciascun)|\ba macchina\b|\bdecina\b|/\d+ pz"
)
MARGIN = 0.05


def _quantity(text: str) -> tuple[Decimal, str, tuple[int, int]] | None:
    s = _MASK.sub(lambda m: "#" * len(m[0]), text.lower())
    for rx in (
        rf"(?:n[.°]|nr\.?|q\.?t[aà]'?\.?:?|pz\.?|x) ?(?P<a>{NUM})(?![\d#])",
        rf"(?<![\w#.,])(?P<a>{NUM}) ?(?:{_U})(?![a-z])",
        rf"^[\s\-*•]*(?P<a>{NUM}) (?=[a-z#])",
        rf"(?P<a>{NUM})\s*$",
    ):
        hits = list(re.finditer(rx, s))
        if len({m["a"] for m in hits}) > 1:
            return None
        if hits:
            m, value = hits[0], parse_number(hits[0]["a"])
            unit = next((n for n, _ in UNITS if m.groupdict().get(n)), "")
            if unit == "DZ":
                value, unit = (value * 12 if value else value), "PZ"
            return (value, unit, m.span()) if value else None
    return None


class Baseline:
    def __init__(self, cat: Catalogue) -> None:
        self.cat, self.bm = cat, BM25(cat.items)
        self.docs = {i.sku: set(tokens(i.desc)) for i in cat.items}

    async def item(self, text: str, margin: float = MARGIN) -> Item | None:
        for tok in re.findall(r"[A-Za-z0-9][A-Za-z0-9./-]{4,}", text):
            if hit := self.cat.codes.get(compact(tok)):
                return hit[0] if hit[0].active else None
        words = set(tokens(text))
        hits = await self.bm.search(text, 5)
        numbers = {t for t in words if t[0].isdigit()}
        fit = [h for h in hits if numbers <= self.docs[h.sku]]
        if not fit or (len(fit) > 1 and fit[0].score - fit[1].score < margin * fit[0].score):
            return None
        best = self.cat.by_sku[fit[0].sku]
        return best if best.active else None

    async def run(self, case: dict[str, Any], margin: float = MARGIN) -> dict[str, Any]:
        """In the shape the scorer takes."""
        mail = parse(case["raw"], received=case.get("sent", ""))
        kind = "altro" if _OTHER.search(norm(mail.subject + " " + mail.text((BODY,)))) else "richiesta"

        def read(role: tuple[str, ...]) -> list[tuple[str, Decimal, str]]:
            out = []
            for x in mail.lines:
                if x.role not in role or not re.search(r"\d", x.text):
                    continue
                for part in re.split(r"(?:, | e )(?=\d+ [a-z])|\. (?=\d+ )", x.text):
                    q = _quantity(part.replace("|", " ").replace(";", " "))
                    if q and re.search(r"[A-Za-z]{3,}", part) and not _NOT_LINE.search(part.lower()):
                        out.append((f"{part[: q[2][0]]} {part[q[2][1] :]}", q[0], q[1]))
            return out

        lines, matches = [], {}
        for n, (text, value, unit) in enumerate(read((BODY, ATTACHMENT)) or read((FORWARDED,)), 1):
            item = await self.item(text, margin)
            qty, ready = value, item is not None and not _FLAG.search(text.lower())
            if item is not None:
                if unit in ("CF", "ROT"):
                    qty, ready = value * item.pack, ready and item.pack > 1 and (unit == "CF" or item.unit == "M")
                elif unit in ("KG", "L") or (unit and unit != item.unit):
                    ready = False
            lines.append(
                {
                    "n": n,
                    "text": text.strip(" -*•|"),
                    "qty": f"{value.normalize():f}",
                    "unit": unit,
                    "flags": [],
                    "heading": "",
                    "code": "",
                    "source": [],
                }
            )
            matches[str(n)] = {"ready": ready, "sure": ready, "sku": item.sku if item else None, "qty": f"{qty.normalize():f}"}
        return {
            "reading": {"kind": kind, "lines": lines if kind == "richiesta" else [], "unread": [], "warnings": []},
            "matches": matches if kind == "richiesta" else {},
            "quote": {},
        }
