# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""From what the customer wrote to one catalogue item, or to a question.

Search proposes, attributes decide. An item is taken only when the text contradicts nothing about it, no other item
fits the text equally well, and every word and number of the text is accounted for. Everything else goes to a person
with the candidates and the attribute that would settle it.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any

from quotedesk import attrs as A
from quotedesk.catalogue import Catalogue, Item
from quotedesk.lexicon import CHUNK, GENERIC, JOIN, reads, stem, without
from quotedesk.memory import Rule
from quotedesk.retrieval import Hybrid
from quotedesk.textnorm import compact, edit_distance, norm, tokens
from quotedesk.vocab import LONG, fix_typos

OK, AMBIGUOUS, NOT_FOUND, CONFLICT, REPLACED, CONFIRM = "ok", "ambiguous", "not_found", "conflict", "replaced", "confirm"
STATUS_IT = {
    OK: "trovato", AMBIGUOUS: "ambiguo", NOT_FOUND: "non trovato", CONFLICT: "in contraddizione", REPLACED: "fuori produzione", CONFIRM: "da confermare",
}  # fmt: skip
TOP = 6


@dataclass
class Candidate:
    sku: str
    desc: str
    score: float
    wrong: list[str] = field(default_factory=list)
    silent: list[str] = field(default_factory=list)


@dataclass
class Match:
    status: str
    sku: str | None = None
    reason: str = ""
    candidates: list[Candidate] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)  # attributes that would settle an ambiguous line
    unexplained: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    rule_ids: list[int] = field(default_factory=list)
    how: str = ""  # code | attributes | memory | person

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


#: "2RS o ZZ", "oppure equivalente": a choice the customer left open is not ours to make
_ALTERNATIVE = re.compile(
    r"\boppure\b|(?<![a-z-])o (?!ring)(?=[a-z0-9])|\bin alternativa\b|\beventualment\w*|\bsimil\w*|\bsolo se\b|\baltrimenti\b|\bequivalent\w*|\bpreferibil\w*"
)
_CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9./_-]{3,}[A-Za-z0-9]")


def codes_in(text: str, catalogue: Catalogue) -> list[tuple[str, list[Item]]]:
    """Every exact catalogue code in the text (our SKU or the maker's), with or without its separators."""
    found: list[tuple[str, list[Item]]] = []
    words = text.split()
    spans = _CODE.findall(text) + [" ".join(p) for n in (2, 3) for p in zip(*(words[i:] for i in range(n)), strict=False)]
    for span in spans:
        key = compact(span)
        known = any(compact(f[0]) == key for f in found)
        if not known and len(key) >= 5 and any(c.isdigit() for c in key) and key in catalogue.codes:
            found.append((span, catalogue.codes[key]))
    return found


def near_codes(text: str, catalogue: Catalogue) -> list[Item]:
    """Codes one edit away from something that looks like one of ours: suggestions for a person, never a match."""
    out: list[Item] = []
    for span in _CODE.findall(text):
        key = compact(span)
        if len(key) < 7 or not re.search(r"[a-z]{3}", key) or not re.search(r"\d{2}", key):
            continue
        for code, items in catalogue.codes.items():
            if code[:2] == key[:2] and edit_distance(key, code, 1) <= 1:
                out += [i for i in items if i not in out]
    return out[:TOP]


def _agrees(item: Item, read: dict[str, frozenset[str]]) -> bool:
    return all(k in item.attrs and item.attrs[k] in v for k, v in read.items())


def unexplained(text: str, item: Item) -> list[str]:
    """Words and numbers of the request that nothing accounts for, compared one by one with the item. A word is accounted for only
    if it is in the item's own description, belongs to the trade, or gives an attribute the value the item has. A word that
    gives an attribute another value contradicts, even when the rest of the line said the right one ("6204 2RS ZZ")."""
    have = (
        set(tokens(item.desc)) | set(tokens(" ".join(item.attrs.values()))) | set(tokens(item.sku)) | set(tokens(item.mfr_code))
    )
    if item.attrs.get("size", "") in {str(v) for v in A.GLOVES.values()}:
        have |= {k for k, v in A.GLOVES.items() if str(v) == item.attrs["size"]}
    stems = {stem(h) for h in have if h[0].isalpha() and len(h) > 2}
    # the 2 of "2RS" is no number of the item, it is part of a name; the m of "M8" is no word of it
    loose = re.compile(r"(?<![a-ln-wyz\d.])\d+(?:\.\d+)?(?![a-wyz\d])|\d+(?:\.\d+)?(?= ?(?:kg|ml|mm|l|m|mmq|g|litri)\b)")
    numbers = Counter(f"{float(h):g}" for h in loose.findall(norm(item.desc).replace("ø", " ")))
    names = set(CHUNK.findall(norm(item.desc)))
    for h in loose.findall(norm(" ".join(item.attrs.values())).replace("ø", " ")):
        numbers[f"{float(h):g}"] = max(numbers[f"{float(h):g}"], 1)
    generic = GENERIC.get(item.family, frozenset())
    chunks = CHUNK.findall(norm(text))
    out: list[str] = []
    for k, c in enumerate(chunks):
        if c in JOIN or c in generic:
            continue
        around = [
            " ".join(chunks[a:b])
            for a in range(max(0, k - 2), k + 1)
            for b in range(k + 1, min(len(chunks), k + 3) + 1)
            if b - a > 1
        ]
        fams = set(A.families(c))
        if fams and not (item.family in fams or any(item.family in A.NARROWS.get(f, set()) for f in fams)):
            if c not in have and stem(c) not in stems:
                out.append(c)
            continue
        alone = reads(item.family, c)
        windows = [
            w for w in around if _agrees(item, r := reads(item.family, w)) and r and r != reads(item.family, without(w, c))
        ]
        if re.fullmatch(r"[\d./x*-]+", c):
            nums = [f"{float(t):g}" for t in tokens(c) if re.fullmatch(r"\d+(?:\.\d+)?", t)]
            if nums and all(numbers[n] >= nums.count(n) for n in nums):
                for n in nums:
                    numbers[n] -= 1
                continue
            if alone and _agrees(item, alone) and len(alone) >= len(nums):
                continue
            if windows and len(nums) < 2:
                continue
            out.append(c)
            continue
        if alone:
            sized = re.fullmatch(r"[mø]?(\d+(?:\.\d+)?)(?:x\d+(?:\.\d+)?)+", c)
            if sized and any(
                numbers[n] < 1
                for n in (f"{float(t):g}" for t in tokens(c) if t[0].isdigit())
                if n != f"{A.COARSE.get(int(float(sized[1])), 0):g}"
            ):
                out.append(c)
                continue
            if _agrees(item, alone) or any(
                _agrees(item, {k: v for k, v in reads(item.family, w).items() if k in alone}) for w in windows
            ):
                for n in (f"{float(t):g}" for t in tokens(c) if re.fullmatch(r"\d+(?:\.\d+)?", t)):
                    numbers[n] -= 1
                continue
            out.append(c)
            continue
        if fams or (c in have and (len(c) > 1 or c in names)) or (len(c) > 2 and stem(c) in stems) or windows:
            continue
        pieces = tokens(c)  # "ucp208", "din125", "a50"
        if (
            len(pieces) > 1
            and all(x in have or (x[0].isalpha() and stem(x) in stems) or x in generic for x in pieces)
            and compact(c) in compact(f"{item.desc} {item.sku} {item.mfr_code} {' '.join(item.attrs.values())}")
        ):
            continue
        # a slip of one letter in a long word of the item's own description
        if len(c) >= 6 and any(len(h) >= 6 and edit_distance(c, h, 1) <= 1 for h in have if h[0] == c[0]):
            continue
        out.append(c)
    return list(dict.fromkeys(out))


class Matcher:
    def __init__(self, catalogue: Catalogue, search: Hybrid) -> None:
        self.cat, self.search = catalogue, search
        words = {t for i in catalogue.items for t in tokens(i.desc) if t.isalpha() and len(t) >= 5}
        self.vocabulary = frozenset(words | LONG)

    async def match(self, text: str, *, code: str = "", rules: list[Rule] | None = None, heading: str = "") -> Match:
        rules = rules or []
        full = f"{heading} {text}".strip() if heading else text
        key = compact(f"{code} {text}")

        # 1. an approved rule of this customer ("VT88" means this item)
        for r in rules:
            if r.kind == "alias" and r.key and (rest := self._without(r.key, code, text)) is not None:
                item = self.cat.by_sku.get(r.value)
                if item is None or not item.active:
                    continue
                stray = [
                    w
                    for w in unexplained(f"{heading} {rest}", item)
                    if w not in ("codice", "cod", "art", "nostro", "ns", "vs", "rif", "n")
                ]
                if _ALTERNATIVE.search(norm(rest)) or stray:
                    why = f"La regola n. {r.id} dice {item.sku}, ma la riga aggiunge: {', '.join(stray[:5]) or 'una scelta'}."
                    return Match(
                        CONFIRM, None, why, [self._cand(item, 1.0)], [], stray or ["oppure"], rule_ids=[r.id], how="memory"
                    )
                return Match(OK, item.sku, f"Regola approvata n. {r.id}: «{r.key}» per questo cliente è {item.sku}.", [self._cand(item, 1.0)],
                             rule_ids=[r.id], how="memory")  # fmt: skip

        # 2. a catalogue code
        found = codes_in(f"{code} {text}" if code else text, self.cat)
        items = list({i.sku: i for _, its in found for i in its}.values())
        if len(items) == 1:
            return self._by_code(items[0], found[0][0], full)
        if len(items) > 1:
            return Match(
                AMBIGUOUS, None, "La riga contiene più codici di catalogo.", [self._cand(i, 1.0) for i in items[:TOP]], ["codice"]
            )

        # 3. the description
        fixed = fix_typos(full, self.vocabulary)
        m = await self._by_attributes(fixed, rules)
        if code and m.status == OK and len(compact(code)) >= 4 and compact(code) not in compact(text):
            m.status, m.reason = CONFIRM, f"Il codice «{code}» non è nel catalogo; la descrizione corrisponde a questo articolo."
        if m.status in (NOT_FOUND, CONFIRM, AMBIGUOUS) and (near := near_codes(f"{code} {text}", self.cat)):
            m.candidates = [self._cand(i, 0.9) for i in near] + [c for c in m.candidates if c.sku not in {i.sku for i in near}]
            m.candidates = m.candidates[:TOP]
            if m.status == NOT_FOUND:
                m.status, m.reason = CONFIRM, "Codice non in catalogo: ne esiste uno che differisce di un carattere."
        if not key:
            return Match(NOT_FOUND, reason="Riga senza descrizione.")
        return m

    @staticmethod
    def _without(alias: str, code: str, text: str) -> str | None:
        """The line without the customer's code, or None if the code is not there as a whole ("VT-88/B" is not "VT-88")."""
        want = compact(alias)
        if not want:
            return None
        if code and compact(code) == want:
            return re.sub(re.escape(code), " ", text, flags=re.I)
        m = re.search(rf"(?<![a-z0-9./_-]){re.escape(norm(alias))}(?![a-z0-9]|[./_-][a-z0-9])", norm(text))
        return f"{norm(text)[: m.start()]} {norm(text)[m.end() :]}" if m else None

    def _cand(self, item: Item, score: float, wrong: list[str] | None = None, silent: list[str] | None = None) -> Candidate:
        return Candidate(item.sku, item.desc, round(score, 4), wrong or [], silent or [])

    def _by_code(self, item: Item, span: str, text: str) -> Match:
        rest = re.sub(re.escape(span), " ", text, flags=re.I)
        wanted = A.parse(rest)
        wrong, _ = A.compare(wanted, item.attrs)
        # a family the rest of the line only hints at ("vite") is compatible when it includes the item's family
        cand = [self._cand(item, 1.0, wrong)]
        if wrong:
            said = ", ".join(A.ATTR_IT.get(k, k) for k in wrong)
            return Match(
                CONFLICT, None, f"Il codice {item.sku} e la descrizione non concordano: {said}.", cand, wrong, how="code"
            )
        if not item.active:
            return self._replaced(item, cand)
        stray = unexplained(rest, item)
        if _ALTERNATIVE.search(norm(rest)):
            return Match(CONFIRM, None, "La riga offre un'alternativa o chiede un equivalente.", cand, [], stray, how="code")
        if stray:
            return Match(
                CONFIRM,
                None,
                f"Accanto al codice, parole o numeri non riconosciuti: {', '.join(stray[:5])}.",
                cand,
                [],
                stray,
                how="code",
            )
        return Match(OK, item.sku, f"Codice {span} in catalogo.", cand, how="code")

    def _replaced(self, item: Item, cand: list[Candidate]) -> Match:
        new = self.cat.by_sku.get(item.replaced_by or "")
        extra = [self._cand(new, 0.5)] if new else []
        tail = f" Sostituto proposto: {new.sku}." if new else ""
        return Match(REPLACED, None, f"{item.sku} è fuori produzione.{tail}", extra + cand, how="code")

    async def _by_attributes(self, text: str, rules: list[Rule]) -> Match:
        wanted = A.parse(text)
        fams = wanted.get("family", frozenset())
        hits = await self.search.search(text, 40)
        score = {h.sku: h.score for h in hits}
        pool = {h.sku: self.cat.by_sku[h.sku] for h in hits if h.sku in self.cat.by_sku}
        if len(wanted) > 1:
            for f in fams:
                pool.update({i.sku: i for i in self.cat.by_family.get(f, [])})
        scored = [(i, *A.compare(wanted, i.attrs)) for i in pool.values()]
        scored.sort(key=lambda s: (len(s[1]), len(s[2]), -score.get(s[0].sku, 0.0), s[0].sku))
        nearest = [self._cand(i, score.get(i.sku, 0.0), w, s) for i, w, s in scored[:TOP]]
        if not fams:
            if not nearest:
                return Match(NOT_FOUND, reason="Nessun articolo somiglia a questa riga.")
            return Match(NOT_FOUND, None, "Tipo di articolo non riconosciuto.", nearest)
        fits = [i for i, w, _ in scored if not w]
        if not fits:
            why = ", ".join(A.ATTR_IT.get(k, k) for k in (nearest[0].wrong if nearest else []))
            return Match(NOT_FOUND, None, f"Nessun articolo corrisponde{': ' + why + ' non a catalogo' if why else ''}.", nearest)
        # an item silent about something the customer asked cannot be better than one that states it
        best_silent = min(len(A.compare(wanted, i.attrs)[1]) for i in fits)
        fits = [i for i in fits if len(A.compare(wanted, i.attrs)[1]) == best_silent]
        assumptions: list[str] = []
        used: list[int] = []
        fits = self._conventions(fits, wanted, assumptions)
        fits = self._defaults(fits, wanted, rules, assumptions, used)
        if len(fits) > 1:
            missing = self._differences(fits, wanted)
            asked = ", ".join(A.ATTR_IT.get(k, k) for k in missing) or "un dettaglio"
            fits.sort(key=lambda i: (not i.active, -score.get(i.sku, 0.0), i.sku))
            return Match(AMBIGUOUS, None, f"{len(fits)} articoli possibili: {'mancano' if len(missing) > 1 else 'manca'} {asked}.", [self._cand(i, score.get(i.sku, 0.0)) for i in fits[:TOP]],
                         missing, assumptions=assumptions, rule_ids=used, how="attributes")  # fmt: skip
        item = fits[0]
        silent = A.compare(wanted, item.attrs)[1]
        cand = [self._cand(item, score.get(item.sku, 0.0), [], silent)]
        if not item.active:
            return self._replaced(item, cand)
        stray = unexplained(text, item)
        if _ALTERNATIVE.search(norm(text)):
            return Match(
                CONFIRM,
                None,
                "La riga offre un'alternativa o chiede un equivalente.",
                cand,
                [],
                stray,
                assumptions,
                used,
                "attributes",
            )
        if silent:
            said = ", ".join(A.ATTR_IT.get(k, k) for k in silent)
            return Match(CONFIRM, None, f"Il catalogo non dice: {said}.", cand, silent, stray, assumptions, used, "attributes")
        if stray:
            return Match(
                CONFIRM,
                None,
                f"Parole o numeri non riconosciuti: {', '.join(stray[:5])}.",
                cand,
                [],
                stray,
                assumptions,
                used,
                "attributes",
            )
        return Match(OK, item.sku, "Tutte le caratteristiche richieste corrispondono e nessun altro articolo va bene.", cand, [], [], assumptions, used,
                     "memory" if used else "attributes")  # fmt: skip

    @staticmethod
    def _conventions(fits: list[Item], wanted: A.Attrs, notes: list[str]) -> list[Item]:
        fam = {i.family for i in fits}
        if len(fam) != 1:
            return fits
        for key, value in A.CONVENTIONS.get(next(iter(fam)), {}).items():
            if key in wanted:
                continue
            kept = [i for i in fits if i.attrs.get(key) == value]
            if kept and len(kept) < len(fits):
                notes.append(f"{A.ATTR_IT.get(key, key)} normale ({value}) se non indicato")
                fits = kept
        return fits

    @staticmethod
    def _defaults(fits: list[Item], wanted: A.Attrs, rules: list[Rule], notes: list[str], used: list[int]) -> list[Item]:
        """Approved habits of this customer: 'when the finish is not said, zinc plated'."""
        for r in rules:
            if r.kind != "default" or len(fits) < 2 or r.key in wanted:
                continue
            kept = [i for i in fits if i.family == r.family and i.attrs.get(r.key) == r.value]
            others = {i.family for i in fits} - {r.family}
            if kept and not others and len(kept) < len(fits):
                notes.append(f"regola n. {r.id}: {A.ATTR_IT.get(r.key, r.key)} = {r.value}")
                used.append(r.id)
                fits = kept
        return fits

    @staticmethod
    def _differences(fits: list[Item], wanted: A.Attrs) -> list[str]:
        if len({i.family for i in fits}) > 1:
            return ["family"]
        keys = sorted({k for i in fits for k in i.attrs} - {"curve"})
        varying = [k for k in keys if len({i.attrs.get(k) for i in fits}) > 1]
        unsaid = [k for k in varying if k not in wanted]
        out = unsaid or varying
        return [k for k in out if not (k == "cls" and "mat" in out) and not (k == "norm" and len(out) > 2)] or out
