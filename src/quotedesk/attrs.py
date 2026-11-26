# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""What a customer wrote, as attributes a catalogue item either has, has not, or contradicts.

``parse(text)`` returns attribute -> set of acceptable values. A set, because "inox" allows A2 and A4 and "viti" allows
four families. Nothing here guesses: an attribute that is not in the text is absent, and the matcher then has to ask.
"""

from __future__ import annotations

import re
from typing import Any

from quotedesk.textnorm import norm

Attrs = dict[str, frozenset[str]]
COARSE = {3: 0.5, 4: 0.7, 5: 0.8, 6: 1.0, 8: 1.25, 10: 1.5, 12: 1.75, 14: 2.0, 16: 2.0, 20: 2.5}
SCREWS = {"vite_te", "vite_tcei", "vite_tspei", "vite_bombata"}

#: family -> how Italian buyers call it. First match wins, so the specific comes before the generic.
FAMILY_RULES: list[tuple[tuple[str, ...], str]] = [
    (("chiave_brugola",), r"chiav\w* (?:a |esagonal\w* |per )?(?:brugol|esagon|a l\b)|brugole\b(?!.*\bm ?\d)"),
    (("chiave_comb",), r"chiav\w* combinat"),
    (("bussola",), r"\bbussol"),
    (("giunto_catena",), r"\bgiunt\w*.{0,12}(?:caten|\d\db)|falsa? maglia"),
    (("catena",), r"\bcaten[ae]\b"),
    (("golfare",), r"\bgolfar"),
    (("grower",), r"\bgrower|\brond\w*.{0,20}(?:elast|spacc)|\bdin ?127\b"),
    (("rondella_larga",), r"\brond\w*.{0,30}(?:larg|fascia)|\bdin ?9021\b|fasci\w larga"),
    (("rondella",), r"\brond\w*|\bdin ?125\b|\bros(?:ett)?[ae]\b"),
    (("dado_auto",), r"auto ?bl(?:oc|\b)|autofren|\bdin ?985\b|\bdad[oi]\b.{0,12}\bab\b"),
    (("autoperforante",), r"autoperf|\bdin ?7504\b"),
    (("rivetto",), r"\brivett"),
    (("barra",), r"\bbarr[ae]\b.{0,4}filett|\bdin ?975\b|barre? m ?\d"),
    (("tassello",), r"\btassell"),
    (("seeger_albero",), r"(?:seeger|anell\w* elastic|\bse[eg]+er\w*).{0,24}alber|(?:seeger|anell\w* elastic).{0,14}\b(?:e|471)\b|\bdin ?471\b"),
    (("seeger_foro",), r"(?:seeger|anell\w* elastic).{0,24}for[oi]|\bdin ?472\b"),
    (("seeger_albero", "seeger_foro"), r"\bseeger|\banell\w* elastic"),
    (("spina",), r"\bspin[ae]\b|\bdin ?6325\b"),
    (("linguetta",), r"\blinguett|\bdin ?6885\b|\bchiavett"),
    (("maschio",), r"\bmaschi\w? (?:a macchina|per filett|hss|m ?\d)|\bmaschiator|maschi(?:o|etto)? m ?\d"),
    (("vite_tspei",), r"\btspei\b|\btsei\b|\bt\.?s\.?p\.?e\.?i\b|svasat|\bdin ?7991\b|\b10642\b|\b(?:uni|iso) ?5933\b"),
    (("vite_bombata",), r"bombat|\b7380\b|\btbei\b"),
    (("vite_tcei",), r"\btcei\b|\btce\b|\bt\.c\.e\.i|cilindric\w*.{0,14}(?:esag|brug|incass|cav)|\bdin ?912\b|\b4762\b|\b5931\b|\bbrugol\w*"),
    (("vite_te",), r"\bt\.?e\.?\b(?=.*\d)|test\w* esag|\bbullon|\bvit[ei]\w* esag|\bdin ?93[13]\b|\b4017\b|\b4014\b|\b573[79]\b"),
    (("dado",), r"\bdad[oi]\b|\bdin ?934\b|\b4032\b|\buni ?5588\b"),
    (("pressacavo",), r"\bpressacav|\bpressa cav|\bpassacav"),
    (("vite_te", "vite_tcei", "vite_tspei", "vite_bombata"), r"\bvit[ei]\w?\b|\bvt\b"),
    (("supporto",), r"\bsupport\w*|\buc[pf] ?\d{3}\b"),
    (("cuscinetto",), r"\bcusc\w*|\bcuscinet|\b6[0-3]\d{2} ?-?(?:2rs\w?|zz|2z)\b"),
    (("paraolio",), r"\bpara ?oli\w*|\banell\w* (?:di )?tenut|\bcorteco"),
    (("oring",), r"\bo[- ]?ring\w*|\bor\b(?=.*\d)|\bguarnizion\w*.{0,10}(?:or\b|toric)|\banell\w* toric"),
    (("cinghia",), r"\bcinghi\w*|\bcinghie"),
    (("raccordo_ott",), r"\bnippl\w*|\bnippel|\bmanicott\w*|\btapp[oi]\b|\bgomit\w*.{0,14}ottone|raccord\w*.{0,14}ottone"),
    (("raccordo",), r"\braccord\w*|\bracc\b|\binnest\w* rapid|\bgomit\w*|\bpush ?in"),
    (("tubo_idr",), r"\b[12] ?s[nc]\b|tub\w*.{0,12}(?:idraul|oleodin|alta press)"),
    (("tubo_pneu",), r"\btub\w*.{0,30}(?:poliuret|\bpu\b|poliamm|nylon|\bpa ?12\b|rilsan|pneum|aria)|\brilsan|\btub[oi]\b(?=.*(?:\bø ?\d|\d ?x ?\d|blu|ner|ross|traspar))"),
    (("valvola_sfera",), r"\bvalvol\w*.{0,14}sfer|\brubinett\w*.{0,12}sfer|\bvalvol\w*"),
    (("fascetta_inox",), r"\bfascett\w*.{0,24}(?:string|tubo|inox|metall|\bw ?[24]\b|\bvite)"),
    (("fascetta",), r"\bfascett\w*.{0,24}(?:nylon|plast|elettr|cabl|ner|natural|bianc)|\bfascett\w*.{0,4}\d+(?:\.\d+)? ?x ?\d{2,3}"),
    (("fascetta", "fascetta_inox"), r"\bfascett"),
    (("punta_muro",), r"\bpunt\w*.{0,20}(?:sds|muro|tassellator|widia|cemento)"),
    (("punta",), r"\bpunt[ae]\b|\bpunte\b|\bdin ?338\b"),
    (("disco_lamellare",), r"\blamellar|\bdisch?\w*.{0,24}gran"),
    (("disco_taglio",), r"\bdisch?\w*.{0,14}tagli|\bdisc[oh]i? (?:x|per|da) (?:tagl|flex|smerigl)|\bdisch?[oi]\b"),
    (("carta",), r"\bcart[ae]\b.{0,14}(?:abras|vetr|gran)|\bfogl\w*.{0,12}abras|carta vetrata"),
    (("guanti",), r"\bguant"),
    (("scarpe",), r"\bscarp\w*|\bantinfortun\w*"),
    (("occhiali",), r"\bocchial"),
    (("mascherina",), r"\bmascherin\w*|\bffp ?[123]\b|\bfacciali filtr"),
    (("cuffia",), r"\bcuffi\w*"),
    (("casco",), r"\bcasc[oh]i?\b|\belmett"),
    (("cordina",), r"\bcordin\w*|\bfs ?17\b|\bn0?7v|\bh07v|unipolar"),
    (("cavo",), r"\bcav[oi]\b|\bfg ?(?:16|7)"),
    (("interruttore",), r"\bmagnetoterm\w*|\binterruttor\w*|\bmgt\b|\bmt\b(?=.*\b[cd] ?\d)"),
    (("nastro",), r"\bnastr\w*|\bteflon\b"),
    (("grasso",), r"\bgrass[oi]\b"),
    (("olio",), r"\boli[oi]?\b"),
    (("frenafiletti",), r"\bfrena ?filett|\bbloccafilett|\bfrenafilett"),
    (("spray",), r"\bspray\b|\bsbloccant\w*|\bbombolett|\bpuliscicontatt|\bcercafugh"),
]  # fmt: skip
_FAMILY = [(fams, re.compile(rx)) for fams, rx in FAMILY_RULES]

FAMILY_IT = {
    "vite_te": "vite testa esagonale", "vite_tcei": "vite TCEI", "vite_tspei": "vite svasata TSPEI", "vite_bombata": "vite testa bombata",
    "dado": "dado", "dado_auto": "dado autobloccante", "rondella": "rondella", "rondella_larga": "rondella fascia larga", "grower": "grower",
    "barra": "barra filettata", "tassello": "tassello", "golfare": "golfare", "autoperforante": "vite autoperforante", "rivetto": "rivetto",
    "seeger_albero": "seeger per albero", "seeger_foro": "seeger per foro", "spina": "spina", "linguetta": "linguetta",
    "cuscinetto": "cuscinetto", "supporto": "supporto", "paraolio": "paraolio", "oring": "O-ring", "cinghia": "cinghia", "catena": "catena",
    "giunto_catena": "giunto catena", "raccordo": "raccordo rapido", "raccordo_ott": "raccordo in ottone", "tubo_pneu": "tubo pneumatico",
    "tubo_idr": "tubo idraulico", "valvola_sfera": "valvola a sfera", "fascetta_inox": "fascetta stringitubo", "punta": "punta", "punta_muro": "punta da muro",
    "maschio": "maschio", "disco_taglio": "disco da taglio", "disco_lamellare": "disco lamellare", "carta": "carta abrasiva",
    "chiave_brugola": "chiave a brugola", "chiave_comb": "chiave combinata", "bussola": "bussola", "guanti": "guanti", "scarpe": "scarpe",
    "occhiali": "occhiali", "mascherina": "mascherina", "cuffia": "cuffia", "casco": "casco", "cavo": "cavo", "cordina": "cordina",
    "interruttore": "interruttore", "pressacavo": "pressacavo", "fascetta": "fascetta nylon", "nastro": "nastro", "grasso": "grasso", "olio": "olio",
    "spray": "spray", "frenafiletti": "frenafiletti",
}  # fmt: skip
ATTR_IT = {
    "family": "tipo di articolo", "thread": "filetto", "length": "lunghezza", "norm": "norma", "mat": "materiale o finitura", "cls": "classe di resistenza",
    "diam": "diametro", "dims": "misure", "bearing": "sigla", "seal": "schermi", "play": "gioco", "profile": "profilo", "chain": "passo e file",
    "kind": "tipo", "tube": "diametro del tubo", "gas": "filetto gas", "color": "colore", "hose": "tipo di tubo", "dn": "DN", "conn": "attacchi",
    "range": "campo di serraggio", "disc": "diametro del disco", "thick": "spessore", "use": "materiale da lavorare", "grit": "grana", "size": "taglia o formato",
    "valve": "valvola", "cores": "conduttori", "section": "sezione", "poles": "poli", "curve": "curva e corrente", "amp": "corrente", "vg": "viscosità",
    "liters": "litri", "ml": "millilitri", "pitch": "passo", "pg": "filetto PG", "letter": "curva", "finish2": "due materiali insieme", "belt_mm": "misura in millimetri", "level": "livello", "form": "forma", "screen": "schermatura",
}  # fmt: skip

#: the same screw under DIN, ISO and UNI numbers (public equivalences used by Italian buyers)
NORMS = {
    "4017": "933", "5739": "933", "4014": "931", "5737": "931", "4762": "912", "5931": "912", "10642": "7991", "5933": "7991", "4032": "934", "5588": "934",
    "7089": "125", "6592": "125", "7093": "9021", "6593": "9021", "1751": "127", "7473": "985", "10511": "985", "15480": "7504",
}  # fmt: skip
THREADED = SCREWS | {"dado", "dado_auto", "rondella", "rondella_larga", "grower", "barra", "golfare", "maschio", "pressacavo"}
NUTS = {"dado", "dado_auto", "rondella", "rondella_larga", "grower"}
COLORS = {
    "giallo-verde": r"giall\w*[ /-]*verd\w*|\bg/?v\b|verd\w*[ /-]*giall\w*", "nero": r"\bner[oiae]\b", "blu": r"\bblu\b", "rosso": r"\bross[oiae]\b", "trasparente": r"\btraspar\w*|\bneutr[oi]\b",
    "marrone": r"\bmarron\w*", "grigio": r"\bgrig\w*", "bianco": r"\bbianc\w*", "giallo": r"\bgiall\w*", "naturale": r"\bnatural\w*|\bbianc\w*", "verde": r"\bverd[ei]\b",
}  # fmt: skip
GLOVES = {"xs": 6, "s": 7, "m": 8, "l": 9, "xl": 10, "xxl": 11}
INCH_WORDS = {
    "mezzo pollice": '1/2"',
    "un pollice": '1"',
    "tre quarti": '3/4"',
    "un quarto": '1/4"',
    "due pollici": '2"',
    "da mezzo": '1/2"',
}


#: a general word followed by a more precise one means the precise one ("dado ... autobloccante")
NARROWS: dict[str, set[str]] = {
    "dado": {"dado_auto"}, "rondella": {"rondella_larga", "grower"}, "punta": {"punta_muro"}, "cavo": {"cordina"}, "raccordo": {"raccordo_ott"},
    "disco_taglio": {"disco_lamellare"}, "seeger_albero": {"seeger_foro"}, "vite_te": {"vite_tcei", "vite_tspei", "vite_bombata", "autoperforante"},
    "vite_tcei": {"vite_tspei", "vite_bombata", "autoperforante"},
}  # fmt: skip


def families(text: str) -> tuple[str, ...]:
    """The catalogue families this text can mean, or () when no product word is recognised.

    The head noun comes first in Italian ("fascetta a vite", "raccordo per tubo"), so the earliest match wins, unless a
    later one is a narrower kind of it ("viti ... TCEI").
    """
    t = re.sub(
        r"\b(?:uni|iso)[ .-]*(?:en ?)?(?:iso ?)?(\d{4,5})\b",
        lambda m: f"din {NORMS[m[1]]}" if m[1] in NORMS else m[0],
        norm(text),
    )
    hits = [(m.start(), order, fams) for order, (fams, rx) in enumerate(_FAMILY) if (m := rx.search(t))]
    if not hits:
        return ()
    _, _, head = min(hits)
    narrower = [
        h
        for h in sorted(hits)
        if set(h[2]) < set(head) or (len(head) == 1 and len(h[2]) == 1 and h[2][0] in NARROWS.get(head[0], set()))
    ]
    if set(head) <= SCREWS and any(h[2] == ("autoperforante",) for h in hits):
        return ("autoperforante",)
    return narrower[0][2] if narrower else head


def _one(value: object) -> frozenset[str]:
    return frozenset({str(value)})


def _num(x: str) -> str:
    return f"{float(x):g}"


def parse(text: str, fams: tuple[str, ...] | None = None) -> Attrs:
    """Attributes the text states. ``fams`` overrides the family (used when a line inherits its heading's product)."""
    t = norm(text)
    for words, inch in INCH_WORDS.items():
        t = t.replace(words, inch)
    fam = set(fams if fams is not None else families(t))
    out: Attrs = {}
    if fam:
        out["family"] = frozenset(fam)
    screws = bool(fam & SCREWS) or not fam
    threaded = bool(fam & THREADED) or not fam

    # norms -------------------------------------------------------------------------------------------------------
    norms = {NORMS.get(n, n) for n in re.findall(r"\b(?:din|uni|iso)[ .-]*(?:en ?)?(?:iso ?)?(\d{3,5})\b", t)}
    if norms & {
        "933",
        "931",
        "912",
        "7991",
        "7380",
        "934",
        "985",
        "125",
        "9021",
        "127",
        "975",
        "580",
        "582",
        "471",
        "472",
        "6325",
        "6885",
        "338",
        "7504",
    }:
        out["norm"] = frozenset(norms)
    elif norms and fam & (SCREWS | NUTS):
        out["norm"] = frozenset(norms)  # a norm the catalogue does not have: it must contradict, not vanish

    if fam & {"vite_te"} and "norm" not in out:
        if re.search(
            r"\b(?:tutto filetto|filetto (?:totale|completo)|t\.? ?f\.?(?= )|(?:interamente|completamente|tutta?) filettat\w+)", t
        ):
            out["norm"] = _one("933")
        elif re.search(r"\b(?:filetto parziale|parzialmente filettat\w+|gambo parziale|mezzo filetto)", t):
            out["norm"] = _one("931")

    # threads and lengths -----------------------------------------------------------------------------------------
    if threaded:
        m = re.search(
            r"\bm ?(\d{1,2})(?: ?x ?(\d(?:\.\d+)?))? ?(?:x|/|\*|lungh\w*\.?|\bl[ .=:]*|per) ?(\d{1,4})\b(?! ?(?:pz|pezzi|nr|conf|cf|mt|m\b))",
            t,
        )
        if m:
            out["thread"], out["length"] = _one(f"M{int(m[1])}"), _one(int(m[3]))
            if m[2] and COARSE.get(int(m[1])) != float(m[2]):
                out["pitch"] = _one(_num(m[2]))
        else:
            m = re.search(r"\bm ?(\d{1,2})\b(?!\.\d)", t)
            if m:
                out["thread"] = _one(f"M{int(m[1])}")
                long = re.search(r"\b(?:lungh\w*|l)[ .=:]*(\d{1,4})\b(?! ?(?:pz|t|lt|litri))", t)
                if long and screws:
                    out["length"] = _one(int(long[1]))
            elif (fam & SCREWS and (m := re.search(r"(?<![\d.])(\d{1,2}) ?x ?(\d{1,3})\b(?! ?x)", t))) or (
                fam & SCREWS and (m := re.search(r"\bø ?(\d{1,2})\b.{0,10}?\b(?:lungh\w*|l)[ .=:]*(\d{1,3})\b", t))
            ):
                out["thread"], out["length"] = _one(f"M{int(m[1])}"), _one(int(m[2]))
            elif fam & (NUTS | {"barra", "golfare", "pressacavo", "maschio"}):
                m = re.search(
                    r"(?:\bø|\bda ?|\bper ?|\bdiametro ?|\bmis\w*\.? ?|[a-z]\w+ )(\d{1,2})\b(?! ?(?:mm\b)?[x/.]|\d| ?(?:pz|nr|mt|m\b|kg|conf|cf|metr|scat|pezz))",
                    re.sub(r"\b(?:din|uni|iso)[ .-]*\d+", "", t),
                )
                m = m or re.search(
                    r"(?:^| )(\d{1,2})(?= |$)(?! ?(?:pz|nr|mt|kg|conf|cf))", re.sub(r"\b(?:din|uni|iso)[ .-]*\d+", "", t)
                )
                if m and int(m[1]) in (4, 5, 6, 8, 10, 12, 14, 16, 20, 24):
                    out["thread"] = _one(f"M{int(m[1])}")
        if fam & {"barra"} and "length" not in out and re.search(r"\b(?:1|un) ?(?:metro|mt|m)\b|\bm ?1\b|1000", t):
            out["length"] = _one(1000)
        if (
            fam & {"barra"}
            and re.search(r"\b(?:2|due|3|tre) ?(?:metri|mt|m)\b(?! lineari)", t)
            and re.search(r"\bda (?:2|due|3|tre)", t)
        ):
            out["length"] = _one(int(re.search(r"\bda (2|3|due|tre)", t)[1].replace("due", "2").replace("tre", "3")) * 1000)  # type: ignore[index]
    if fam & {"pressacavo"} and (m := re.search(r"\bpg ?(\d+)\b", t)):
        out["pg"] = _one(m[1])
        out.pop("thread", None)

    # class and material ------------------------------------------------------------------------------------------
    if (m := re.search(r"(?<![\d.x])(8[. ]8|10[. ]9|12[. ]9)(?![\d.])", t)) and (screws or fam & NUTS):
        out["cls"] = _one(m[1].replace(" ", "."))
        if fam and fam <= {"dado", "dado_auto"}:
            out["cls"] = _one({"8.8": "8", "10.9": "10", "12.9": "12"}[m[1].replace(" ", ".")])
    mats: set[str] = set()
    if re.search(r"zinc\w* a caldo|zincat\w* caldo|\bhdg\b", t):
        mats.add("zincato a caldo")
    elif re.search(r"\bzin[cg]?\w*|\bzn\b|\bzncat\w*|\bgalvaniz", t) and not fam & {"spray"}:
        mats.add("zincato")
    if re.search(r"\bbrun\w*|\bburnit\w*", t) or (fam and fam <= SCREWS and re.search(r"\bner[ae]\b|\bnero\b", t)):
        mats.add("brunito")
    if re.search(r"\ba ?4\b|\b(?:aisi ?)?316l?\b", t) and not fam & {"valvola_sfera", "carta"}:
        mats.add("inox A4")
    elif re.search(r"\ba ?2\b|\b(?:aisi ?)?304\b", t):
        mats.add("inox A2")
    elif re.search(r"\binox\b|\binoss\w*|\bacciaio inossid\w*", t):
        mats |= {"inox A2", "inox A4"} if not fam & {"valvola_sfera"} else {"inox 316"}
    if fam & {"valvola_sfera"} and re.search(r"\b316l?\b|\bss\b", t):
        mats = {"inox 316"}
    if fam & {"valvola_sfera"} and re.search(r"\b304\b", t):
        mats = {"inox 304"}
    if re.search(r"\botton\w*", t) and fam & {"valvola_sfera", "pressacavo", "raccordo_ott", "dado", "rondella"} | (fam & SCREWS):
        mats.add("ottone")
    if fam & {"paraolio", "oring"}:
        if re.search(r"\bnbr\b|\bnitril\w*", t):
            mats.add("NBR")
        if re.search(r"\bfkm\b|\bfpm\b|\bviton\b", t):
            mats.add("FKM")
        if re.search(r"\bepdm\b|\bsilicon\w*|\bptfe\b", t):
            mats.add("altro elastomero")
    if fam & {"tubo_pneu"}:
        if re.search(r"poliuret\w*|\bpu\b|\bpur\b", t):
            mats.add("PU")
        if re.search(r"poliamm\w*|\bnylon\b|\brilsan\b|\bpa ?1?2?\b", t):
            mats.add("PA12")
        if re.search(r"\bpvc\b|\bpolietil\w*|\bptfe\b|\bteflon\b", t):
            mats.add("altro materiale")
    if fam & {"pressacavo", "fascetta", "tassello"} and re.search(r"\bnylon\b|\bplast\w*|\bpoliam\w*", t):
        mats.add("nylon")
    if fam & {"punta"}:
        mats.clear()
        if re.search(r"cobalt\w*|\bhss[ -]?(?:co|e)\b|\bco ?[58]\b|\bhsse\b", t):
            mats.add("HSS-Co")
        elif re.search(r"\bhss\b", t):
            mats.add("HSS")
        if re.search(r"metallo duro|\bhm\b|integral\w*", t):
            mats.add("metallo duro")
    if fam & {"fascetta_inox"}:
        mats = {m2.upper().replace(" ", "") for m2 in re.findall(r"\bw ?\d\b", t)} or (
            {"W4"} if re.search(r"\binox\b", t) else set()
        )
    if fam & {"rivetto"}:
        mats = (
            {"alluminio/alluminio"}
            if re.search(r"allum\w*/allum\w*|alu/alu", t)
            else {"alluminio"}
            if re.search(r"allum\w*|\balu\b", t)
            else ({"inox"} if mats & {"inox A2", "inox A4"} else ({"rame"} if "rame" in t else set()))
        )
    if fam & {
        "disco_taglio",
        "disco_lamellare",
        "spray",
        "olio",
        "grasso",
        "cavo",
        "cordina",
        "catena",
        "giunto_catena",
        "cuscinetto",
        "maschio",
    }:
        mats = {x for x in mats if fam & {"catena", "giunto_catena", "cuscinetto"} and x.startswith("inox")}
    if mats:
        out["mat"] = frozenset(mats)
        groups = {"inox" if m.startswith("inox") else m for m in mats}
        if len(groups) > 1 and not re.search(r"\bo\b|/|oppure", t):
            out["finish2"] = frozenset(mats)  # "zincate nere", "NBR inox": no item is both

    # dimensions --------------------------------------------------------------------------------------------------
    num = r"(\d+(?:\.\d+)?)"
    trio = re.search(rf"(?<![\d.]){num} ?[x/*-] ?{num} ?[x/*-] ?{num}(?![\d.])", t)
    if trio and fam & {"paraolio", "linguetta"}:
        out["dims"] = _one("x".join(_num(x) for x in trio.groups()))
    pair = re.search(rf"(?<![\d./]){num} ?(?:mm)? ?[x/*] ?ø? ?{num}(?![\d./])", t)
    if pair and not trio:
        a, b = sorted((float(pair[1]), float(pair[2])))
        if fam & {"oring"}:
            out["dims"] = _one(f"{b:g}x{a:g}")
        elif (fam & {"fascetta"} and not fam & {"fascetta_inox"}) or fam & {"autoperforante", "rivetto"}:
            out["dims"] = _one(f"{a:g}x{b:g}")
        elif fam & {"spina", "tassello"}:
            out["diam"], out["length"] = _one(f"{a:g}"), _one(f"{b:g}")
        elif fam & {"punta_muro"}:
            out["diam"] = _one(f"{a:g}")
        elif fam & {"tubo_pneu"}:
            out["tube"] = _one(f"{b:g}")
    if fam & {"fascetta_inox"} and (m := re.search(r"(?<!\d)(\d{1,2}) ?(?:-|/|a|x|÷) ?(\d{2})\b", t)):
        out["range"] = _one(f"{int(m[1])}-{int(m[2])}")
        out.setdefault("family", frozenset({"fascetta_inox"}))
        if fam == {"fascetta", "fascetta_inox"}:
            out["family"] = frozenset({"fascetta_inox"})
    if (
        fam
        & {"seeger_albero", "seeger_foro", "tassello", "spina", "punta", "punta_muro", "chiave_brugola", "chiave_comb", "bussola"}
        and "diam" not in out
    ):
        clean = re.sub(r"\b(?:din|uni|iso)[ .-]*\d+|\bco ?[58]\b|\b1/2\b\"?|\b\d+%|\bsds\b", " ", t)
        m = re.search(rf"\bø ?{num}", clean) or re.search(rf"\b{num} ?mm\b", clean) or re.search(rf"\b(?:mm|da|di|d|e|i|mis\w*|ch|n)[ .=]*{num}\b", clean) or (
            re.search(rf"(?:[a-z]\w+[ .-]+){num}\b(?! ?(?:pz|nr|conf|cf|scat|pezz|kg))", clean) if fam & {"seeger_albero", "seeger_foro", "punta", "chiave_brugola", "chiave_comb", "bussola"} else None)  # fmt: skip
        if m:
            out["diam"] = _one(_num(m[1]))

    # bearings ----------------------------------------------------------------------------------------------------
    if (not fam or fam & {"cuscinetto"}) and (m := re.search(r"(?<![a-z\d.x-])(6[0-9]\d{2})(?![\d.]|\s*x)", t)):
        out["bearing"] = _one(m[1])
        out.setdefault("family", frozenset({"cuscinetto"}))
        seal = re.search(r"\b(2 ?rs\w?|2 ?rsh|ddu|llu|zz|2 ?z)(?![a-z])", t[m.end() :].replace("-", " ")) or re.search(
            r"\b(2rs\w?|zz|2z)\b", t
        )
        if seal:
            out["seal"] = _one("ZZ" if seal[1].replace(" ", "") in ("zz", "2z") else "2RS")
        elif re.search(r"schermi?\w* (?:in )?gomma|gommin\w*", t):
            out["seal"] = _one("2RS")
        elif re.search(r"schermi?\w* (?:in )?(?:lamiera|metall\w*|ferro)", t):
            out["seal"] = _one("ZZ")
        elif re.search(r"\bapert[oi]\b|senza schermi", t):
            out["seal"] = _one("aperto")
        if re.search(r"\bc ?3\b", t):
            out["play"] = _one("C3")
        elif re.search(r"\bc ?[24]\b", t):
            out["play"] = _one("altro")
    if (not fam or fam & {"supporto"}) and (m := re.search(r"\buc([pfl]+) ?-?(\d{3})\b", t)):
        out["bearing"] = _one(f"UC{m[1].upper()}{m[2]}")
        out.setdefault("family", frozenset({"supporto"}))

    # drives ------------------------------------------------------------------------------------------------------
    if fam & {"cinghia"} and (m := re.search(r"\b(spz|spa|spb|xpz|xpa|a|b|c|z)[ .-]?(\d{2,4})\b(?! ?(?:pz|nr|pezzi))", t)):
        out["profile"], out["length"] = _one(m[1].upper()), _one(int(m[2]))
        if m[1] in "ab" and re.match(r" ?mm\b", t[m.end() :]):
            out["belt_mm"] = _one("mm")  # A and B belts are catalogued in inches
    if fam & {"catena", "giunto_catena"} and (m := re.search(r"\b(0?[568]|1[0268])[ -]?b(?:[ -/]?([123]))?(?!\d)", t)):
        rows = m[2] or ("1" if re.search(r"semplic\w*|simplex|singol\w*", t) else "2" if re.search(r"doppi\w*|duplex", t) else "")
        code = f"{int(m[1]):02d}B"
        out["chain"] = _one(f"{code}-{rows}") if rows else frozenset({f"{code}-1", f"{code}-2"})

    # fluids ------------------------------------------------------------------------------------------------------
    if fam & {"raccordo", "raccordo_ott", "valvola_sfera", "tubo_idr"}:
        g = re.search(r"(?<![\d/])(1 ?1/4|1 ?1/2|[1357]/(?:2|4|8|16))(?![\d/])", t)
        if g:
            out["gas"] = _one(re.sub(r"^1 ?(?=1/)", "1 ", g[1]))
        elif m := re.search(r"(?<![\d/.])([12]) ?(?:\"|''|pollic\w*)", t):
            out["gas"] = _one(m[1])
        elif fam & {"raccordo"} and (m := re.search(r"\bm ?([57])\b", t)):
            out["gas"] = _one(f"M{m[1]}")
        out.pop("thread", None)
        out.pop("length", None)
        if fam & {"tubo_idr"}:
            out.pop("gas", None)
    if fam & {"raccordo"}:
        kind = None
        if re.search(r"\bgomit\w*|\ba l\b|\bad angolo|\b90 ?°", t):
            kind = "gomito"
        elif re.search(r"\ba ?t\b|\bt\b(?! ?\d)|\bti\b|\btee\b", t):
            kind = "t"
        elif re.search(r"\ba ?y\b|\by\b", t):
            kind = "y"
        elif re.search(r"intermed\w*|unione|giunzion\w*|tubo[ -]+tubo", t):
            kind = "intermedio"
        elif re.search(r"\bd[ir]+[ir]tt\w*|\bdirit\w*|\bdritt\w*", t):
            kind = "diritto"
        if kind:
            out["kind"] = _one(kind)
        gas_free = re.sub(r"(?<!\d)\d/\d+|\bm ?[57]\b|\b90 ?°", " ", t)
        m = re.search(
            r"(?:\bø|tubo|per|da|tub\.|d\.?) ?ø? ?(?:da )?(4|6|8|10|12|14|16)\b(?! ?(?:pz|nr|pezzi|conf))", gas_free
        ) or re.search(r"(?<![\d.])(4|6|8|10|12|14) ?(?:mm\b|x|-|/| *$)", re.sub(r"(\d+) ?[x-] ?\d/\d", r"\1 x ", gas_free))
        if m:
            out["tube"] = _one(m[1])
    if fam & {"raccordo_ott"}:
        for kind, rx in (
            ("nipplo", r"\bnipp\w*"),
            ("manicotto", r"\bmanicott\w*"),
            ("gomito", r"\bgomit\w*"),
            ("tappo", r"\btapp\w*"),
        ):
            if re.search(rx, t):
                out["kind"] = _one(kind)
    if fam & {"tubo_pneu"} and "tube" not in out:
        m = re.search(r"(?:\bø|\bda|\bdiam\w*\.?|\bde) ?(\d{1,2})\b(?! ?(?:m|mt|metri)\b)", t) or re.search(
            r"\b(\d{1,2}) ?mm\b", t
        )
        if m:
            out["tube"] = _one(int(m[1]))
    if fam & {"tubo_idr"} and (m := re.search(r"\b([12]) ?s[nc]\b", t)):
        out["hose"] = _one(m[0].replace(" ", "").upper())
    if fam & {"tubo_idr", "valvola_sfera"} and (m := re.search(r"\bdn ?(\d{1,2})\b", t)):
        out["dn"] = _one(int(m[1]))
    if fam & {"tubo_idr"} and "dn" not in out and (m := re.search(r"(?<![\d/])([1357]/(?:2|4|8|16)|1(?=\"))", t)):
        dn = {"1/4": 6, "5/16": 8, "3/8": 10, "1/2": 12, "5/8": 16, "3/4": 19, "1": 25}.get(m[1])
        if dn:
            out["dn"] = _one(dn)
    if fam & {"valvola_sfera"} and (
        m := re.search(r"\b(ff|mf|mm|f/f|m/f|f\.f\.?|m\.f\.?)(?![a-z])|\bfemmina[ /-]*femmina\b|\bmaschio[ /-]*femmina\b", t)
    ):
        s = re.sub(r"[^a-z]", "", m[0])
        out["conn"] = _one({"femminafemmina": "FF", "maschiofemmina": "MF"}.get(s, s.upper()))

    # tools -------------------------------------------------------------------------------------------------------
    if fam & {"maschio", "golfare"}:
        if fam & {"maschio"}:
            if re.search(r"passant\w*|imbocco", t):
                out["kind"] = _one("passante")
            elif re.search(r"ciech\w*|cieco|elica|elicoid\w*", t):
                out["kind"] = _one("cieco")
            out.pop("length", None)
        else:
            if re.search(r"femmin\w*|\b582\b", t):
                out["kind"] = _one("femmina")
            elif re.search(r"maschi\w*|\b580\b", t):
                out["kind"] = _one("maschio")
    if fam & {"disco_taglio", "disco_lamellare"}:
        if m := re.search(r"(?<!\d)(115|125|150|180|230)(?!\d)", t):
            out["disc"] = _one(m[1])
            if fam & {"disco_taglio"} and (k := re.search(r"(?:x|sp\w*\.? ?|spess\w* ?) ?(\d(?:\.\d)?)(?![\d])", t[m.end() :])):
                out["thick"] = _one(_num(k[1]))
        if (re.search(r"\binox\b", t) and not re.search(r"acciaio[ /]*inox|ferro", t)) or re.search(
            r"acciaio[ /]+inox|\binox\b", t
        ):
            out["use"] = _one("inox")
        elif re.search(r"\bacciaio\b|\bferro\b|\bmetallo\b", t):
            out["use"] = _one("acciaio")
        elif re.search(r"\balluminio\b|\bmuro\b|\bcemento\b|\bmarmo\b", t):
            out["use"] = _one("altro")
    if fam & {"disco_lamellare", "carta"} and (m := re.search(r"\b(?:gran\w*|gr|p|k|vetrat\w|abrasiv\w)[ .]*(\d{2,3})\b", t)):
        out["grit"] = _one(m[1])
    if fam & {"disco_taglio", "disco_lamellare"} and "grit" in out:
        out["family"] = frozenset({"disco_lamellare"})

    if fam & {"linguetta"} and (m := re.search(r"\bforma ([a-c])\b", t)):
        out["form"] = _one(m[1].upper())
    if fam & {"raccordo_ott"} and (m := re.search(r"\b(ff|mm|mf|m/f|f/f|m/m)(?![a-z])", t)):
        out["conn"] = _one(re.sub(r"[^A-Z]", "", m[1].upper()))
    # protective equipment ----------------------------------------------------------------------------------------
    if fam & {"guanti"}:
        if (
            m := re.search(r"\b(?:tg|taglia|taglie|mis|misura|n|nr|numero|size)[ .:]*(\d{1,2}|xs|s|m|l|xl|xxl)\b", t)
            or re.search(r"\b(xs|xl|xxl|[sml])$", t)
            or re.search(r"\b(7|8|9|10|11)$", t)
        ):
            out["size"] = _one(GLOVES.get(m[1], m[1]))
        for kind, rx in (
            ("nitrile", r"\bnitril\w*"),
            ("antitaglio", r"anti ?taglio|antitagl\w*"),
            ("fiore", r"\bfiore\b|\bpelle\b|\bcuoio\b"),
        ):
            if re.search(rx, t):
                out["kind"] = _one(kind)
        if re.search(r"\blattice\b|\bmonouso\b|\bvinile\b|\bneoprene\b", t):
            out["kind"] = _one("altro")
    if fam & {"guanti"} and (m := re.search(r"\blivello ([a-f])\b", t)):
        out["level"] = _one(m[1].upper())
    if fam & {"scarpe"}:
        if m := re.search(r"\bs ?(3|1 ?p|1|2)\b", t):
            out["kind"] = _one("S" + m[1].replace(" ", "").upper())
        if m := re.search(r"\b(3[5-9]|4[0-9])\b", t):
            out["size"] = _one(m[1])
        if re.search(r"\balt[ae]\b|stival\w*|scarponcin\w*", t):
            out["kind"] = _one("altro")
    if fam & {"mascherina"}:
        if m := re.search(r"\bffp ?([123])\b|\bp([123])\b", t):
            out["kind"] = _one(f"FFP{m[1] or m[2]}")
        if re.search(r"senza valv\w*|s/valv\w*|no valv\w*", t):
            out["valve"] = _one("senza")
        elif re.search(r"valv\w*", t):
            out["valve"] = _one("con")
    if fam & {"occhiali"}:
        for kind, rx in (
            ("trasparenti", r"traspar\w*|chiar\w*|neutr\w*"),
            ("fumé", r"\bfum[e']\w*|scur\w*"),
            ("a mascherina", r"mascherin\w*"),
        ):
            if re.search(rx, t):
                out["kind"] = _one(kind)
    if fam & {"cuffia"} and (m := re.search(r"\b(?:snr ?)?(\d{2}) ?(?:db)?\b", t)):
        out["kind"] = _one(f"SNR {m[1]}")

    # electrical --------------------------------------------------------------------------------------------------
    if fam & {"cavo"}:
        if m := re.search(r"(?<![\d.])([2-7]) ?(g|x) ?(\d{1,2}(?:\.\d+)?)", t):
            out["cores"], out["section"] = _one(f"{m[1]}{'G' if m[2] == 'g' else 'x'}"), _one(_num(m[3]))
        if m := re.search(r"\bfg ?16|\bfg ?7|\bfror\b|\bfg ?17|\bh0[57]rn", t):
            out["kind"] = _one(
                "FG16OR16"
                if re.match(r"fg ?16$", m[0]) and not re.search(r"fg ?16 ?h|fg ?16 ?m|fg ?16 ?(?:or)? ?1[0-57-9]", t)
                else m[0].upper() + "*"
            )
        if re.search(r"\bschermat\w*", t):
            out["screen"] = _one("si")
    if (
        fam & {"cordina"}
        and (m := re.search(r"\b(?:1 ?[xg] ?)?(\d{1,2}(?:\.\d+)?) ?(?:mmq|mm2|mm²|mm\b|mmq\.)", re.sub(r"450/750", "", t)))
    ) or (
        fam & {"cordina"}
        and (m := re.search(r"\b(?:sez\w*\.?|da|1 ?x) ?(\d{1,2}(?:\.\d+)?)\b(?! ?(?:m|mt|metri)\b)", re.sub(r"450/750", "", t)))
    ):
        out["section"] = _one(_num(m[1]))
    if fam & {"cordina"} and re.search(r"\bfg ?1[67]|\bh0[57]|\bn0?7v", t):
        out["kind"] = _one("altro tipo")
    if fam & {"cordina"} and "section" not in out and (m := re.search(r"(?<![\d.x/])([12]\.5)(?![\d.])", t)):
        out["section"] = _one(_num(m[1]))
    if fam & {"interruttore"}:
        if m := re.search(r"\b1 ?p ?\+ ?n\b|\b([1234]) ?p\b|\bbipolar\w*|\btripolar\w*|\bquadripolar\w*", t):
            s = m[0].replace(" ", "")
            out["poles"] = _one("1P+N" if "+" in s else {"b": "2P", "t": "3P", "q": "4P"}.get(s[0], s.upper()))
        if m := re.search(r"\b([bcdk]) ?(\d{1,2})\b(?! ?k)", t):
            out["letter"], out["amp"] = _one(m[1].upper()), _one(int(m[2]))
        else:
            if m := re.search(r"\b(\d{1,2}) ?a(?:mp\w*)?\b", t):
                out["amp"] = _one(int(m[1]))
            if m := re.search(r"\bcurva ([bcdk])\b", t):
                out["letter"] = _one(m[1].upper())
    if fam & {"tubo_pneu", "cordina", "casco", "nastro", "fascetta"}:
        for color, rx in COLORS.items():
            if re.search(rx, t) and not ("color" in out and color in ("giallo", "verde")):
                if color == "naturale" and not fam & {"fascetta"}:
                    continue
                if color == "bianco" and fam & {"fascetta"}:
                    continue
                out["color"] = out.get("color", frozenset()) | _one(color)
        if "color" in out and "giallo-verde" in out["color"]:
            out["color"] = _one("giallo-verde")
    if fam & {"nastro"}:
        for kind, rx in (("isolante", r"isolant\w*"), ("ptfe", r"\bptfe\b|teflon"), ("telato", r"telat\w*|american\w*")):
            if re.search(rx, t):
                out["kind"] = _one(kind)

    # chemicals ---------------------------------------------------------------------------------------------------
    if fam & {"grasso"} and (m := re.search(r"(?<![\d.])(\d{1,4}) ?(kg|gr|g|grammi|chil\w*)\b", t)):
        out["size"] = _one(f"{m[1]}{'kg' if m[2][0] in 'kc' else 'g'}")
    if fam & {"olio"}:
        if m := re.search(r"\b(?:vg|hm|hlp|iso)[ -]*(\d{2,3})\b", t) or re.search(
            r"\b(22|32|46|68|100|150|220|320)\b(?! ?(?:l\b|lt|litri|kg))", t
        ):
            out["vg"] = _one(m[1])
        if m := re.search(r"(?<![\d.])(\d{1,3}) ?(?:l\b|lt\b|litri)", t):
            out["liters"] = _one(m[1])
        if re.search(r"idraul\w*|\bhlp\b|\bhm\b|oleodin\w*", t):
            out["kind"] = _one("idraulico")
        elif re.search(r"riduttor\w*|ingran\w*|cambi\w*", t):
            out["kind"] = _one("riduttori")
        elif re.search(r"motor\w*|compressor\w*|taglio", t):
            out["kind"] = _one("altro")
    if fam & {"spray"}:
        for kind, rx in (("sbloccante", r"sblocc\w*"), ("zinco", r"\bzinc\w*"), ("contatti", r"contatt\w*"), ("silicone", r"silicon\w*"),
                         ("freni", r"\bfren[oi]\b|sgrass\w*"), ("cercafughe", r"cercafugh\w*|fughe")):  # fmt: skip
            if re.search(rx, t):
                out["kind"] = _one(kind)
    if fam & {"frenafiletti"}:
        for kind, rx in (("medio", r"\bmedi[oa]\b"), ("forte", r"\bfort[ei]\b|\balta\b"), ("debole", r"\bdebol\w*|\bbassa\b")):
            if re.search(rx, t):
                out["kind"] = _one(kind)
        if m := re.search(r"\b(\d{2,3}) ?ml\b", t):
            out["ml"] = _one(m[1])
    return out


#: what a buyer means when he does not say it (industry convention, shown on the line as an assumption)
CONVENTIONS: dict[str, dict[str, str]] = {"cuscinetto": {"play": "CN"}}


def item_attrs(item: dict[str, Any]) -> dict[str, str]:
    """A catalogue item's attributes as strings, with the derived ones a customer may state instead."""
    out = {k: (f"{v:g}" if isinstance(v, float | int) and not isinstance(v, bool) else str(v)) for k, v in item["attrs"].items()}
    out["family"] = str(item["family"])
    if m := re.search(r"livello ([A-F])\b", item.get("desc", "")):
        out["level"] = m[1]
    if item["family"] == "linguetta":
        out["form"] = "A"
    if item["family"] == "raccordo_ott" and (m := re.search(r"\b(MM|FF|MF)\b", item.get("desc", ""))):
        out["conn"] = m[1]
    if item["family"] == "cavo":
        out["screen"] = "no"
    if "curve" in out:
        out["letter"], out["amp"] = out["curve"][0], out["curve"][1:]
    return out


#: no catalogue item has these: asking for a fine pitch or a PG thread is asking for something else
EXCLUSIVE = frozenset({"pitch", "pg", "finish2", "belt_mm"})


def compare(wanted: Attrs, have: dict[str, str]) -> tuple[list[str], list[str]]:
    """(contradicted, not stated by the item). Both empty: the item is everything the customer asked for."""
    wrong: list[str] = []
    silent: list[str] = []
    for key, values in wanted.items():
        if key not in have:
            (wrong if key in EXCLUSIVE else silent).append(key)
        elif have[key] not in values:
            wrong.append(key)
    return wrong, silent
