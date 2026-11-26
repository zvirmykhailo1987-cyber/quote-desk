# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The quantity of one request line, told apart from sizes, norms, codes, dates and prices.

Everything that is a dimension is masked first; what is left is looked at from the strongest sign ("q.tà 50",
"3 scatole da 100") to the weakest (a bare number at the end). Two strong signs that disagree are not averaged or
chosen between: the line goes to a person.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal

from quotedesk import attrs as A
from quotedesk.textnorm import WORDS, doubtful_number, parse_number

NUM = r"\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:,\d+)?"
MASK = "¤"

UNITS: list[tuple[str, str]] = [
    ("PZ", r"p\.?zz?i?\b\.?|pezz[io]|pcs?\b|cad(?:auno|auna)?\b|unit[a']+\b|nr\b\.?(?! ?\d)|flacon[ei]|bombolett[ae]|cartucc[ae]|barattol[oi]|tanic(?:a|he)\b|fust[oi]\b|secch\w+|tubett[oi]"),
    ("CF", r"conf(?:ezion[ei])?\b\.?|cf\b\.?|scatol[ae]|scat\b\.?|sc\b\.|pacch[io]\w*|pacc[oh]i?\b|bust[ae]|box\b|sacchett[oi]|blister|bls\b"),
    ("ROT", r"rotol[oi]|rot\b\.?|bobin[ae]|matass[ae]|rll?\b"),
    ("M", r"metr[io](?: lineari)?|mt\b\.?|mtl\b|ml\b|m\b(?! ?\d)"),
    ("KG", r"kg\b\.?|chil[io]\b|kilogramm[io]"),
    ("L", r"litr[io]\b|lt\b\.?|l\b"),
    ("PA", r"pai[ao]\b|pa\b(?! ?1[12])|para\b(?! ?ol)"),
    ("COPPIA", r"coppi[ae]\b"),
    ("SET", r"set\b|kit\b|serie\b"),
    ("DZ", r"dozzin[ae]|dz\b\.?"),
    ("CENTO", r"centinai[ao]\b"),
]  # fmt: skip
_UNIT = "|".join(f"(?P<U{i}>{rx})" for i, (_, rx) in enumerate(UNITS))
_CONTAINER = UNITS[1][1] + "|" + UNITS[2][1]
DIAM_FAMILIES = {"punta", "punta_muro", "chiave_brugola", "chiave_comb", "bussola", "seeger_albero", "seeger_foro", "tassello", "spina", "dado", "dado_auto", "rondella", "rondella_larga",
                 "grower", "raccordo", "tubo_pneu", "raccordo_ott", "barra", "golfare", "maschio", "cordina"}  # fmt: skip
METRE_FAMILIES = {"tubo_pneu", "tubo_idr", "cavo", "cordina", "catena"}
#: families whose size is written "a x b" (or that take a length): everywhere else a final "x n" is a quantity
PAIR = {"vite_te", "vite_tcei", "vite_tspei", "vite_bombata", "autoperforante", "rivetto", "spina", "tassello", "oring", "paraolio", "linguetta", "fascetta", "tubo_pneu", "raccordo", "cavo", "cordina",
        "disco_taglio", "fascetta_inox", "barra"}  # fmt: skip


#: how unit columns are abbreviated; a unit that is not here nor in UNITS is asked about, not ignored
CELL_UNITS: dict[str, tuple[str, Decimal]] = {
    "n": ("PZ", Decimal(1)), "nr": ("PZ", Decimal(1)), "pz": ("PZ", Decimal(1)), "pcs": ("PZ", Decimal(1)), "cad": ("PZ", Decimal(1)), "mgl": ("PZ", Decimal(1000)), "mig": ("PZ", Decimal(1000)),
    "mille": ("PZ", Decimal(1000)), "cen": ("PZ", Decimal(100)), "cto": ("PZ", Decimal(100)), "sc": ("CF", Decimal(1)), "cf": ("CF", Decimal(1)), "ct": ("CF", Decimal(1)), "conf": ("CF", Decimal(1)),
    "rt": ("ROT", Decimal(1)), "rl": ("ROT", Decimal(1)), "rot": ("ROT", Decimal(1)), "pa": ("PA", Decimal(1)), "mt": ("M", Decimal(1)), "m": ("M", Decimal(1)), "ml": ("M", Decimal(1)), "kg": ("KG", Decimal(1)), "lt": ("L", Decimal(1)),
}  # fmt: skip


@dataclass
class Qty:
    value: Decimal | None = None
    unit: str = ""  # PZ, M, KG, L, CF, ROT, PA, SET; '' when not said
    span: tuple[int, int] = (0, 0)
    strength: int = 9  # 1 container, 2 label, 3 unit, 4 leading, 5 trailing sign, 6 words, 7 bare number, 9 none
    flags: list[str] = field(default_factory=list)


def low(text: str) -> str:
    """Lower case without accents, same length as the input (offsets stay valid)."""
    out = []
    for ch in text:
        c = {
            "×": "x",
            "Ø": "ø",
            "∅": "ø",
            "⌀": "ø",
            "“": '"',
            "”": '"',
            "″": '"',
            "’": "'",
            "–": "-",
            "—": "-",
            "\u00a0": " ",
            "º": "°",
            "\t": " ",
        }.get(ch, ch)
        c = c.lower()[:1] or ch
        d = unicodedata.normalize("NFD", c)
        out.append(d[0] if c != "ø" and len(d) > 1 else c)
    return "".join(out)


_PZ_AHEAD = r"(?! ?(?:pz|pezz|nr\b|conf|cf\b|scat|metri|mt\b|rotol))"
_MASKS = [
    r"€ ?\d[\d.,]*|\d[\d.,]* ?(?:€|euro\b)|\beuro ?\d[\d.,]*",
    r"\b\d{3}\.\d{5}\b",
    r"\bm ?\d{1,2} ?x ?[0-2][.,]\d+ ?x ?\d{1,4}\b",
    r"\bm ?\d{1,2} ?[x*/] ?\d{1,4}(?:[.,]\d+)?\b",
    r"\bm ?\d{1,2}\b(?=[ .,;)]|$)",
    r"\b(?:din|iso|uni)[ .-]*(?:en ?)?(?:iso ?)?\d{3,5}\b(?:-\d)?",
    r"(?<![\d.,x])(?:8[.,]8|10[.,]9|12[.,]9)(?![\d,])",
    r"ø ?\d+(?:[.,]\d+)?(?:(?: ?x ?|-|/)\d+(?:[.,]\d+)?(?! ?(?:pz|pezzi|nr)\b)(?![\d.,]))*(?: ?mm)?",
    r"(?<![\d.,])\d+(?:[.,]\d+)?(?: ?mm)? ?[x*] ?ø?(?!6[0-3]\d{2}\b)\d+(?:[.,]\d+)?(?:(?: ?[x*] ?|[/-])\d+(?:[.,]\d+)?)?(?![\d])(?: ?mm\b| ?mq\b)?",
    r"(?<![\d.,])\d{2}[-/]\d{2}[-/]\d{1,2}(?:[-/]\d{2,4})?\b(?= ?(?:nbr|fkm|viton|mm)|\D|$)",
    r"(?<!\d)(?:1 )?\d/\d{1,2}(?![\d/])(?: ?(?:\"|pollic\w+|gas))?",
    r"\b\d{1,2} ?(?:\"|''|pollic\w+)",
    r"\b\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}\b|\b\d{1,2}/\d{1,2}\b",
    r"\b\d+(?:[.,]\d+)? ?(?:mmq|mm2|mm²|mm|cm|bar|volt|kv|kw|ka|ma|db|sh|micron|°c|°|hp|%|gg|giorni|settiman\w+|ore|anni|mesi)(?![a-z])",
    r"\b\d+ ?(?:gr|g|grammi)\b\.?",
    r"\bcl(?:asse|\.)? ?\.?\d{1,2}(?:[.,]\d)?\b",
    r"\bdiam\w*\.? ?\d+(?:[.,]\d+)?",
    r"\b(?:taglia|tg|taglie|misura|mis|size)\b[ .:]*\d{1,2}\b",
    r"\bgran\w*[ .:]*\d{2,3}\b|\bgr\.? ?\d{2,3}\b|\bp ?\d{2,3}\b" + _PZ_AHEAD,
    r"\bdn ?\d{1,3}\b|\bffp ?[123]\b|\bs[123]p?\b|\bip ?\d\d\b|\ba ?[24]\b(?! ?(?:pz|\d))|\baisi ?\d{3}l?\b|\binox ?(?:304|316)l?\b|\b(?:304|316)l?\b(?= ?(?:$|[ ,;]))" + _PZ_AHEAD,
    r"\bw ?[24]\b|\bpa ?1[12]\b|\b[12] ?s[nc]\b|\bsnr ?\d+\b|\bfs ?17\b|\bfg ?(?:16|7)\w*(?: ?0[.,]6/1)?|\bh0?[57]\w+|\bn07v-?k|\bep ?\d\b|\bpg ?\d+\b|\bhss[- ]?co\w*(?: ?\d)?",
    r"\b(?:vg|hlp|hm|iso vg)[ -]*\d{2,3}\b",
    r"\b[2-7] ?[gx] ?\d+(?:[.,]\d+)?\b",
    r"\b[1-4] ?p(?: ?\+ ?n)?\b(?!z)",
    r"\buc[pfl]+ ?-?\d{3}\b|\b(?:06|08|10|12|16) ?b ?[-/ ]?[123]?\b",
    r"\b(?:spz|spa|spb|xpz|xpa)[ .-]?\d{3,4}\b",
    r"\b6[0-3]\d{2}(?: ?-? ?(?:2rs\w?|2 ?rs|zz|2z|rs))(?: ?c ?3)?\b",
    r"\b(?:tel|cell|fax|p\.? ?iva|cap|iban|rif|prot|fatt\w*|ddt|off\w*|prev\w*|ordine)\b\.?[ :.]*(?:n[.°r]*)?[ :.]*[\d./-]+",
    r"\bcon validita \d+",
]  # fmt: skip
_MASK_RX = [re.compile(m) for m in _MASKS]
_CODEISH = re.compile(r"\b(?=[\w./-]*[a-z])(?=[\w./-]*\d)[a-z0-9][\w./-]{3,}\b")
_NOT_CODE = re.compile(r"^(?:\d+[.,]?\d*(?:pz|pezzi|mt|m|kg|cf|conf|nr|lt|l|pa|rot|x)\.?|(?:x|n|nr|pz|qta)\.?\d+|\d+x)$")


def mask(text: str, fams: tuple[str, ...]) -> str:
    """``text`` (already ``low``) with every dimension, norm, code, date and price replaced by same-length filler."""
    t = text
    fam = set(fams)
    if fam and not fam & PAIR:  # "bussole da 15 x 4": these have one size, so a last "x n" is a quantity
        t = re.sub(r"(?<=[\da-z]) x (?=\d{1,5}\s*$)", " : ", t)

    def blank(m: re.Match[str]) -> str:
        return MASK * len(m[0])

    if fam & METRE_FAMILIES:  # "tubo DN12 m 20": metres, not an M20 thread
        t = re.sub(r"(?<![a-z0-9])m (?=\d{1,4}(?![\d.,/x]))", ": ", t)
    if not fam & {"paraolio", "linguetta"}:  # "rivetti 4x10 x 75": two sizes, then a quantity
        t = re.sub(r"(\d ?x ?\d+(?:[.,]\d+)?) x (?=\d{1,5}\s*$)", r"\1 : ", t)
    for m in list(_CODEISH.finditer(t)):
        if not _NOT_CODE.match(m[0]) and not re.fullmatch(r"\d+(?:[.,]\d+)?x\d.*", m[0]):
            t = t[: m.start()] + MASK * len(m[0]) + t[m.end() :]
    for rx in _MASK_RX:
        t = rx.sub(blank, t)
    if "cuscinetto" in fam:
        t = re.sub(r"\b6[0-3]\d{2}\b" + _PZ_AHEAD, blank, t)
        t = re.sub(r"\bc ?[2345]\b", blank, t)
    if "cinghia" in fam:
        t = re.sub(r"\b[abcz][ .-]?\d{2,3}\b", blank, t)
    if "interruttore" in fam:
        t = re.sub(r"\b[bcdk] ?\d{1,2}\b|\b\d{1,2} ?a(?:mp\w*)?\b", blank, t)
    if fam & {"olio"}:
        t = re.sub(r"(?<!^)(?<!n\. )(?<!n° )\b(?:22|32|46|68|150|220|320)\b(?! ?(?:pz|l\b|lt|litri|kg))", blank, t)
    if fam & {"olio", "grasso"}:
        t = re.sub(r"(?<!^)(?<!\w)\d{1,4} ?(?:kg|l|lt|litri)\b\.?", blank, t)
    if fam & {"frenafiletti", "spray"}:
        t = re.sub(r"\b\d{2,3} ?ml\b", blank, t)
    if "scarpe" in fam and len(re.findall(r"(?<![\w¤])\d+\b", t)) > 1:
        t = re.sub(r"(?<![\w¤])(?:n\.?|nr\.?|num\.?|numero|del)? ?(?:3[89]|4[0-7])\b" + _PZ_AHEAD + r"(?=[^\d]*(?:\d|$))", blank, t, count=1) if not re.match(r"^\W*(?:3[89]|4[0-7])\b ?(?:scarp|pai)", t) else t  # fmt: skip
    if fam & {"fascetta_inox", "fascetta"}:
        t = re.sub(r"(?<!\d)\d{1,2} ?[-/÷] ?\d{2}\b", blank, t)
    if fam & DIAM_FAMILIES:
        t = re.sub(r"\b(?:da|del|mm|ø) ?\d{1,2}(?:[.,]\d+)?(?= (?:pz|pezzi|nr|conf\w*)\b\.? ?\d)", blank, t)
        t = re.sub(r"\b(?:da|del|dell?a|di|d|mm|ch|per|ad?) ?\d{1,2}(?:[.,]\d+)?\b(?! ?(?:pz|pezz|nr\b|conf|cf\b|scat|mt|metri|m\b|rot))" if not fam & {"tubo_pneu", "cordina"} else r"\b(?:da|del|d|mm) ?\d{1,2}\b(?! ?(?:pz|pezz|mt|metri|m\b|rot))", blank, t)  # fmt: skip
    if fam & {"seeger_albero", "seeger_foro"}:  # "seeger E 20", "seeger I 30"
        t = re.sub(r"(?<=seeger )[ei] ?\d{1,2}\b|\b(?:foro|albero|fori|alberi) (?:da )?\d{1,3}\b(?! ?(?:pz|pezzi|nr))", blank, t)
    if "barra" in fam:
        t = re.sub(r"\b(?:da|l=?|lungh\w*\.?) ?\d ?(?:m|mt|metr[oi])\b|\b1 ?(?:m|mt|metro)\b", blank, t)
    return t


_LABEL = r"(?:q\.? ?t\.? ?a'?|quantita'?|qty|pezzi|pz|nr|n°|n\.|n|num\w*|servono|ne servono|occorrono|ordine di|x)"
_RX_CONTAINER = re.compile(
    rf"(?<![\w¤.,])(?:n[.°r]* ?)?(?P<a>{NUM}) ?(?P<c>{_CONTAINER}) ?(?:da|di|x|\(|\(?da) ?(?P<b>{NUM}) ?(?P<u>pz|pezz[io]|mt|m\b|metri|paia|pa\b|kg)?"
)
_RX_LABEL = re.compile(rf"(?<![a-z0-9¤]){_LABEL} ?[:=.]{{0,2}} ?(?P<a>{NUM})(?![\d¤]|[.,/]\d) ?(?:{_UNIT})?")
_RX_UNIT = re.compile(rf"(?<![\w¤.,/])(?P<a>{NUM}) ?(?:{_UNIT})(?![a-z])")
_RX_FIRST = re.compile(
    rf"(?<![a-z0-9¤])(?:(?P<cf>conf(?:ezion[ei])?\b\.?|cf\b\.?|scatol[ae])|(?P<mt>mt\b\.?|metri|mtl\b)|(?P<pa>pai[ao])|(?P<rot>rotol[io]|bobin[ae])|(?P<kg>kg)) ?[:=.]? ?(?P<a>{NUM})(?![\d¤]|[.,/]\d)(?! ?(?:pz|pezz|mt\b|m\b|metri))"
)
_RX_LEAD = re.compile(rf"^(?:circa |ca\.? |almeno |minimo )?[\s\-*•·>(]*(?P<a>{NUM})(?![\d¤/]|[.,]\d) ?(?:x|-|:)? +(?=[a-z¤(\"])")
_RX_TRAIL = re.compile(rf"(?:[-:=>*]|(?<![a-z0-9¤])x|\bper|\.{{3,}}|/) ?(?P<a>{NUM})\s*\.?$")
_RX_PAREN = re.compile(rf"\( ?(?:n[.°r]*|pz\.?|circa|ca\.)? ?(?P<a>{NUM}) ?(?:{_UNIT})? ?\)?[\s.]*$")
_RX_BARE = re.compile(rf"(?<=[ \t¤])(?P<a>{NUM})\s*[.;,]?$")
_RX_WORD = re.compile(
    rf"(?<![a-z¤])(?P<w>{'|'.join(sorted(WORDS, key=len, reverse=True))}) (?:(?P<z>dozzin[ae]|centinai[ao]|decin[ae]|coppi[ae]|pai[ao]|scatol[ae]|confezion[ei]|rotol[oi]|bobin[ae]|matass[ae]|pezz[io]) (?:di )?)?(?=[a-z¤])"
)
_APPROX = re.compile(
    r"\bcirca\b|\bca\b|\bpiu o meno\b|\bindicativ\w+|\ball'incirca\b|\bqualche\b|\balcun[ie]\b|\bdecin[ae] di\b|\bcentinai[ao] di\b|\bminimo\b|\balmeno\b"
)
_MULTI = re.compile(
    rf"(?<![\w¤.,])(?P<a>{NUM}) ?(?:pz|pezzi)? ?(?:/|,|\bo\b|oppure|e|ed) ?(?:(?:{NUM}) ?(?:pz|pezzi)? ?(?:/|-|,|\bo\b|e) ?)?(?P<b>{NUM}) ?(?:pz|pezzi)\b"
)


def _unit_of(m: re.Match[str]) -> str:
    for i, (name, _) in enumerate(UNITS):
        if m.groupdict().get(f"U{i}"):
            return name
    return ""


def _scale(value: Decimal, unit: str) -> tuple[Decimal, str]:
    if unit == "DZ":
        return value * 12, "PZ"
    if unit == "CENTO":
        return value * 100, "PZ"
    if unit == "COPPIA":
        return value * 2, "PZ"
    return value, unit


def find(text: str, fams: tuple[str, ...] = ()) -> Qty:
    """The quantity stated in one segment. ``value`` is None when there is none or the signs disagree."""
    src = low(text)
    c = _RX_CONTAINER.search(mask_light(src))
    if c and (a := parse_number(c["a"])) and (b := parse_number(c["b"])):
        unit = {"m": "M", "p": "PZ", "k": "KG"}.get((c["u"] or "p")[0], "PZ")
        if c["u"] in ("pa", "paia"):
            unit = "PA"
        if re.match(UNITS[2][1], c["c"]) and not c["u"]:
            unit = "M"
        return Qty(a * b, unit, c.span(), 1, _flags(src))
    t = mask(src, fams)
    found: list[Qty] = []
    for strength, rx in ((2, _RX_LABEL), (3, _RX_UNIT)):
        for m in rx.finditer(t):
            value = parse_number(m["a"])
            if value is None or value <= 0:
                continue
            unit = _unit_of(m)
            if strength == 2 and re.match(r"(?:x|servono|occorrono)\b", m[0]) and m.start() > 0 and t[m.start() - 1].isalnum():
                continue
            if not unit and re.match(r"p(?:z|ezzi)", m[0]):
                unit = "PZ"
            value, unit = _scale(value, unit)
            if not any(f.value == value and f.span[0] <= m.start() < f.span[1] for f in found):
                found.append(Qty(value, unit, m.span(), strength))
    if not found:
        for m in _RX_FIRST.finditer(t):
            if value := parse_number(m["a"]):
                unit = next(u for u, g in (("CF", "cf"), ("M", "mt"), ("PA", "pa"), ("ROT", "rot"), ("KG", "kg")) if m[g])
                found.append(Qty(value, unit, m.span(), 3))
        if not found and (paren := _RX_PAREN.search(t)) and (value := parse_number(paren["a"])):
            found.append(Qty(value, _unit_of(paren), paren.span(), 5))
    if multi := _MULTI.search(t):
        a, b = parse_number(multi["a"]), parse_number(multi["b"])
        if a and b and a != b:
            return Qty(None, "PZ", multi.span(), 9, ["qty_multiple"])
    if not found:
        for strength, rx in ((4, _RX_LEAD), (5, _RX_TRAIL)):
            if (hit := rx.search(t)) and (value := parse_number(hit["a"])) is not None and value > 0:
                found.append(Qty(value, "", hit.span(), strength))
    values = {(q.value, q.unit or "PZ") for q in found}
    if len(values) > 1:
        best = min(q.strength for q in found)
        top = [q for q in found if q.strength == best]
        # "n. 10 ... (200 m)" is a contradiction; a label next to a unit at the same place was merged above
        if len({q.value for q in found}) > 1 and (len(top) > 1 or best in (2, 3)):
            return Qty(None, "", found[0].span, 9, ["qty_conflict"])
        found = top
    if found:
        q = min(found, key=lambda f: (f.strength, f.span[0]))
        q.flags = _flags(src)
        return q
    if (w := _RX_WORD.search(t)) and w.start() < 40:
        value = Decimal(WORDS[w["w"]])
        z = w["z"] or ""
        unit = {"d": "PZ", "c": "COPPIA", "p": "PA", "s": "CF", "r": "ROT", "b": "ROT", "m": "ROT"}.get(z[:1], "")
        flags: list[str] = []
        if z.startswith(("dozzin", "decin", "centinai")):
            value *= {"do": 12, "de": 10, "ce": 100}[z[:2]]
            unit = "PZ"
            flags = [] if z.startswith("dozzin") else ["qty_approx"]
        elif z.startswith("coppi"):
            value, unit = value * 2, "PZ"
        elif z.startswith("confez"):
            unit = "CF"
        elif z.startswith("pezz"):
            unit = "PZ"
        elif w["w"] in ("un", "uno", "una") and not z:
            flags = ["qty_article"]  # "una vite" may be an article, not a quantity
        return Qty(value, unit, w.span(), 6, flags + _flags(src))
    if (last := _RX_BARE.search(t)) and (value := parse_number(last["a"])) is not None and value > 0:
        return Qty(value, "", last.span("a"), 7, ["qty_weak", *_flags(src)])
    return Qty()


def mask_light(t: str) -> str:
    """Only what can be confused with 'n boxes of m': threads, sizes, norms."""
    for rx in _MASK_RX[1:9]:
        t = rx.sub(lambda m: MASK * len(m[0]), t)
    return t


def _flags(src: str) -> list[str]:
    return (["qty_approx"] if _APPROX.search(src) else []) + (["qty_decimal"] if doubtful_number(src) else [])


def to_item_unit(
    qty: Decimal, unit: str, item_unit: str, pack: int, family: str, attrs: dict[str, str]
) -> tuple[Decimal | None, list[str]]:
    """The requested quantity in the unit the item is sold in, with what was assumed. None: a person must decide."""
    if unit in ("", item_unit):
        return qty, []
    if unit == "CF":
        if pack > 1:
            return qty * pack, [f"1 confezione = {pack} {item_unit.lower()}"]
        return None, ["il catalogo non indica quanti pezzi ha la confezione"]
    if unit == "ROT":
        if item_unit == "M" and pack > 1:
            return qty * pack, [f"1 rotolo = {pack} m"]
        if item_unit == "PZ" and family == "nastro":
            return qty, []
        return None, ["il catalogo non indica la lunghezza del rotolo"]
    if unit == "PZ" and item_unit == "PA":
        return None, ["si vende a paia: pezzi o paia?"]
    if unit == "PA" and item_unit == "PZ":
        return qty * 2, ["1 paio = 2 pezzi"]
    if unit == "SET":
        return None, ["set, kit o serie: quanti pezzi?"]
    if unit == "M" and family == "barra":
        length = Decimal(attrs.get("length", "1000")) / 1000
        n = qty / length
        return (
            (n, [f"{qty:f} m in barre da {length:f} m"])
            if n == n.to_integral_value()
            else (None, ["metri non multipli della barra"])
        )
    if unit == "PZ" and item_unit == "M":
        return None, ["articolo venduto a metri: pezzi di quale lunghezza?"]
    if unit == "L" and "liters" in attrs:
        n = qty / Decimal(attrs["liters"])
        return (
            (n, [f"{qty:f} litri in confezioni da {attrs['liters']} l"])
            if n == n.to_integral_value()
            else (None, ["litri non multipli della confezione"])
        )
    if unit == "KG" and attrs.get("size", "").endswith("kg"):
        n = qty / Decimal(attrs["size"][:-2])
        return (
            (n, [f"{qty:f} kg in confezioni da {attrs['size']}"])
            if n == n.to_integral_value()
            else (None, ["chili non multipli della confezione"])
        )
    return None, [f"unità richiesta {unit}, articolo venduto in {item_unit}"]


__all__ = ["A", "Qty", "find", "low", "mask", "to_item_unit"]
