# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Words that say nothing that another item of the family does not say as well, and what the attribute parser reads in a word."""

from __future__ import annotations

import re
from functools import lru_cache

from quotedesk import attrs as A
from quotedesk.textnorm import norm

#: harmless words of one trade: they say nothing that another item of the family does not say as well
GENERIC: dict[str, frozenset[str]] = {
    "autoperforante": frozenset({"viti", "vite", "autoperf"}),
    "cuffia": frozenset({"antirumore"}),
    "tubo_pneu": frozenset({"tubo", "tubi", "rotolo", "rotoli", "bobina", "aria", "pneumatico", "pneumatici", "compressa"}),
    "cuscinetto": frozenset({"sfere", "radiale", "radiali", "rigidi", "schermi", "schermo", "gioco"}),
    "guanti": frozenset({"n", "numero", "lavoro", "protezione", "rivestiti"}),
    "grower": frozenset({"rondelle", "rondella", "elastica", "elastiche", "spaccate", "acciaio"}),
    "scarpe": frozenset({"n", "numero", "lavoro", "sicurezza", "antinfortunistiche", "antinfortunistica", "protettive"}),
    "occhiali": frozenset({"protettivi", "protezione", "sicurezza", "lavoro"}),
    "mascherina": frozenset({"filtranti", "facciali", "facciale", "protezione"}),
    "casco": frozenset({"protezione", "cantiere", "lavoro"}),
    "cavo": frozenset({"bobina", "matassa", "rotolo", "elettrico", "elettrici", "conduttori"}),
    "cordina": frozenset({"rotolo", "rotoli", "matassa", "matasse", "bobina", "bobine", "unipolare", "elettrica", "colore"}),
    "tubo_idr": frozenset({"tubo", "tubi", "idraulico", "oleodinamico", "alta", "pressione"}),
    "cinghia": frozenset({"trapezoidale", "trapezoidali", "trapez"}),
    "catena": frozenset({"rulli", "passo"}),
    "giunto_catena": frozenset({"catena", "maglia"}),
    "punta": frozenset({"hss", "co", "elicoidale", "elicoidali", "rettificata", "rettificate", "acciaio"}),
    "punta_muro": frozenset({"muro", "attacco", "plus", "cemento"}),
    "maschio": frozenset({"fori", "maschi", "macchina", "filettare"}),
    "spray": frozenset({"pulisci", "bomboletta", "lubrificante"}),
    "fascetta": frozenset({"elettricista", "cablaggio", "plastica", "cavi"}),
    "fascetta_inox": frozenset({"metalliche", "metallica", "stringitubo", "vite", "acciaio"}),
    "disco_taglio": frozenset({"dischi", "disco", "smerigliatrice", "flex", "mola"}),
    "disco_lamellare": frozenset({"dischi", "disco", "lamellari", "lamellare", "smerigliatrice", "flex"}),
    "carta": frozenset({"vetrata", "fogli", "foglio", "abrasiva"}),
    "olio": frozenset({"iso", "vg", "tanica", "taniche", "fusto", "fusti", "riduttori", "hlp", "hm", "minerale", "viscosita"}),
    "grasso": frozenset({"cartuccia", "secchio", "secchi", "barattolo", "barattoli", "cartucce", "litio"}),
    "paraolio": frozenset({"anello", "anelli", "tenuta"}),
    "oring": frozenset({"o", "or", "guarnizione", "guarnizioni", "ring", "toriche", "torica", "anello", "anelli"}),
    "raccordo": frozenset({"tubo", "rapidi", "rapido", "innesto", "pneumatici", "pneumatico", "push"}),
    "vite_te": frozenset({"te", "t.e", "tutto", "bulloneria", "bulloni", "acciaio", "vite", "viti", "filettate", "filetto"}),
    "vite_tcei": frozenset({"cilindrica", "cilindriche", "testa", "acciaio", "brugola", "esagono", "incassato"}),
    "dado": frozenset({"es", "esag", "acciaio"}),
    "rondella": frozenset({"rosette", "rosetta", "piane", "piana", "acciaio"}),
    "barra": frozenset({"acciaio", "filett", "filettate"}),
    "interruttore": frozenset({"magnetotermici", "automatico", "poli", "curva", "ampere", "modulare"}),
    "pressacavo": frozenset({"plastica"}),
    "spina": frozenset({"cilindrica", "cilindriche", "cilindrici", "acciaio"}),
    "seeger_albero": frozenset({"anello", "anelli", "elastici", "elastico", "alberi"}),
    "seeger_foro": frozenset({"anello", "anelli", "elastici", "elastico"}),
    "chiave_brugola": frozenset({"esagonali", "esagonale"}),
    "supporto": frozenset({"supporti", "ghisa"}),
    "nastro": frozenset({"nastri", "rotolo", "rotoli", "teflon", "filetti"}),
}  # fmt: skip


def stem(word: str) -> str:
    """'zincate', 'zincata', 'zincati' -> 'zincat'; enough for agreement, not a stemmer."""
    return re.sub(r"(?:h?[aeio]|he|hi|ci|chi|che)$", "", word) if len(word) > 4 else word


#: joins the words of a description and says nothing by itself ("a", "con", "senza", "o", "non", "piu" are not here)
JOIN = frozenset(
    [
        "a",
        "ad",
        "di",
        "del",
        "dello",
        "della",
        "dei",
        "degli",
        "delle",
        "da",
        "per",
        "in",
        "al",
        "alla",
        "ai",
        "il",
        "lo",
        "la",
        "i",
        "gli",
        "le",
        "e",
        "ed",
        "tipo",
        "pz",
        "pezzi",
        "pezzo",
        "art",
        "tg",
        "taglia",
        "misura",
        "mis",
        "mm",
        "mmq",
        "mq",
        "classe",
        "cl",
        "aisi",
        "ø",
    ]
)
CHUNK = re.compile(r"[a-z0-9ø]+(?:[./x*+][a-z0-9ø]+)*")


@lru_cache(maxsize=20_000)
def reads(family: str, words: str) -> dict[str, frozenset[str]]:
    """What the attribute parser gets out of these words alone, inside this family."""
    base = A.parse(A.FAMILY_IT.get(family, family), (family,))
    got = A.parse(f"{A.FAMILY_IT.get(family, family)} {words}", (family,))
    return {k: v for k, v in got.items() if k != "family" and base.get(k) != v}


def without(words: str, c: str) -> str:
    """The words with ``c`` replaced by something that means nothing, not removed: "a cricchetto 13" gives a size also because some
    word stands before the number, and that word is then not explained by it."""
    other = "7" if c[0].isdigit() else "xqzxq"
    return " ".join(other if x == c else x for x in words.split())


def foreign_words(text: str, fams: tuple[str, ...]) -> list[str]:
    """Words that none of these families accounts for, without looking at any item."""
    chunks = CHUNK.findall(norm(text))
    whole = A.parse(" ".join(chunks), fams)
    out = []
    for k, c in enumerate(chunks):
        own = set(A.families(c))
        if c in JOIN or own & set(fams) or any(c in GENERIC.get(f, frozenset()) for f in fams):
            continue
        around = [
            c,
            *(
                " ".join(chunks[a:b])
                for a in range(max(0, k - 2), k + 1)
                for b in range(k + 1, min(len(chunks), k + 3) + 1)
                if b - a > 1
            ),
        ]
        if own and not any(set(A.families(w)) & set(fams) and not A.families(w.replace(c, " ")) for w in around[1:]):
            out.append(c)
            continue
        if any(reads(f, w) and reads(f, w) != reads(f, without(w, c)) for f in fams for w in around):
            continue
        if not own and {
            k: v for k, v in A.parse(" ".join(x for j, x in enumerate(chunks) if j != k), fams).items() if k != "family"
        } != {k: v for k, v in whole.items() if k != "family"}:
            continue
        if any(stem(c) in A.FAMILY_IT.get(f, "") and len(c) > 4 for f in fams):
            continue
        out.append(c)
    return out
