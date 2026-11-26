# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The deterministic reader: an e-mail in, request lines out, each tied to the numbered lines it came from.

The first pass reads only what the sender wrote now and the attachments. A second pass, which the graph asks for when
the check or the pricer found something wrong, may also read a forwarded or quoted message, or accept weaker signs. Whatever looks like a product and was not understood is listed in ``unread``: nothing is
dropped in silence.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from functools import lru_cache
from typing import Any, Protocol

from quotedesk import attrs as A
from quotedesk import quantity as Q
from quotedesk.account import account, words
from quotedesk.lexicon import foreign_words
from quotedesk.mailparse import ATTACHMENT, BODY, FORWARDED, QUOTED, Line, Mail, names_product
from quotedesk.textnorm import WORDS, doubtful_number, norm, parse_number
from quotedesk.vocab import LONG, fix_typos

MAX_READ = 1200  # characters of one line the rules try to read; a longer one goes to a person
MAX_JOINTS = 60
MAX_REQUESTS = 60
Feedback = dict[str, Any]  # {"code": older | weak | reread, "text": why, "lines": [mail line numbers]}
REQUEST, ORDER, OTHER, UNSURE = "richiesta", "ordine", "altro", "da_verificare"


@dataclass
class RequestLine:
    n: int
    text: str  # description without the quantity
    qty: str | None
    unit: str
    source: list[int]
    quote: str  # verbatim, from the numbered lines
    code: str = ""
    heading: str = ""
    flags: list[str] = field(default_factory=list)
    delivery: str = ""
    by: str = "rules"
    used: str = ""  # every word of the message this line stands for (account.py subtracts them)
    row: bool = False  # one row of a table
    amount: str = ""  # the words the quantity was read from

    @property
    def full(self) -> str:
        return f"{self.heading} {self.text}".strip()

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RequestLine:
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


@dataclass
class Reading:
    kind: str
    lines: list[RequestLine]
    unread: list[dict[str, Any]] = field(default_factory=list)  # {n, text, why}
    delivery: str = ""  # ISO date asked for the whole request
    delivery_text: str = ""
    warnings: list[str] = field(default_factory=list)
    mode: str = "strict"
    headings: list[int] = field(default_factory=list)  # mail lines used as a heading
    table_heads: list[int] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Reading:
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(
            **{**known, "lines": [RequestLine.from_dict(x) for x in d["lines"]], "unread": [dict(u) for u in d.get("unread", [])]}
        )


class LineReader(Protocol):
    """What the reader sub-graph needs. The rules are one implementation; a model, checked by code, is the other."""

    name: str

    async def read(self, mail: Mail, feedback: list[Feedback]) -> Reading: ...


# what kind of message ------------------------------------------------------------------------------------------------
_AUTO = re.compile(
    r"risposta automatica|automatic reply|out of office|fuori (?:ufficio|sede)|sono assente|saro assente|mailer-daemon|delivery status|mancato recapito"
)
_NEWS = re.compile(
    r"newsletter|disiscriv|unsubscribe|annulla l'iscrizione|promozion\w+ valid|solo per oggi|webinar|sconti fino al|scopri le nostre"
)
_ORDER = re.compile(
    r"conferm\w+ (?:l'|il |il nostro |vostr\w+ |il vostro )?(?:ordine|preventivo|offerta)|\bordiniamo\b|\bvi ordin\w+|\bpassiamo l'ordine|\bprocedete (?:pure )?con l'ordine|ordine d'acquisto|\boda n|\bo\.d\.a|"
    r"procede(?:te|re)(?: pure)?(?: con)?\b|mandam\w+ (?:pure )?tutto|\bprendiamo (?:solo|le posizioni|tutto)|emettete (?:pure )?(?:la )?conferma|\bok (?:procedi|va bene)|^ordine (?:n|di acquisto|fornitore)|\bconfermiamo l'acquisto|in allegato (?:il |ns\.? )?(?:nostro )?ordine|\bnostro ordine n|\baccettiamo (?:la vostra|l')offerta|ordine n[.°r]"
)
_OTHER = re.compile(
    r"\bfattur\w+|\breclam\w+|\bsollecit\w+ (?:di )?pagament|\bddt\b|\bcurriculum\b|\bcandidatur\w+|\bnota di credito|\bestratto conto|\biban\b|merce (?:danneggiat|non conform|arrivata rotta)|"
    r"a che punto|avevate promesso|siamo produttori|\bmoq\b|\bseo\b|prima pagina|\bannull\w+ (?:la )?richiesta|\brispondi (?:si|a questa)\b|tracking|\bspedizion\w+ n|dove si trova|non e (?:ancora )?arrivat"
)
_REQUEST = re.compile(
    r"\bpreventiv\w+|\bofferta\b|\bofferte\b|\bquotazion\w+|\bquotar\w+|\bquotate\w*|\bprez+[oi]\b|\brdo\b|\bcost[oi]\b|\bcosterebb\w+|\bdisponibil\w+|\bquanto (?:viene|costa|mi fate|verrebbe)|"
    r"\brichiest\w+|\bservirebb\w+|\bservono\b|\bserve\b|\bci servono|\bavremmo bisogno|\bavrei bisogno|\bnecessit\w+|\bfornir\w+|\bfornitura\b|\bcerchiamo\b|\bcerco\b|\bmi fate sapere|\bpotete darmi|\boccorr\w+|\bvorrei\b|\bvorremmo\b|\bmi mandate"
)


_ASKS_PRICE = re.compile(
    r"\bquot(?:ate|are|ami|aci|azion\w+|i)\b|\bprezz[oi] (?:e|di|per|a|dei|delle)\b|\b(?:chied|richied)\w+ .{0,30}(?:prezz|preventiv|offert|quotazion)|\bpreventiv\w+ per\b|\bvostra migliore offerta\b|\bmi fate (?:il|un) prezzo|\bquanto (?:cost|vien)\w+"
)


def classify(subject: str, text: str, n_lines: int, n_products: int | None = None) -> str:
    """``n_products``: lines that name a product we know of; a complaint about "2 boxes" has none."""
    s, t = norm(subject), norm(text)
    both = f"{s} {t}"
    named = n_lines if n_products is None else n_products
    if _AUTO.search(both) and not named:
        return OTHER
    asks = bool(_REQUEST.search(both))
    if _NEWS.search(both):
        return (
            OTHER
            if n_lines == 0
            or not re.search(r"preventiv|quotaz|offerta per", t)
            or re.search(r"unsubscribe|disiscriv|annulla l'iscrizione", t)
            else UNSURE
        )
    if _ORDER.search(both):
        # "ad integrazione del nostro ordine vi chiediamo prezzo per ...": a question about a price is a request
        return UNSURE if named and _ASKS_PRICE.search(t) else ORDER
    if _OTHER.search(both):
        if not (n_lines if n_products is None else n_products):
            return OTHER
        return UNSURE if not re.search(r"preventiv|quotaz|quotare|offerta", both) else REQUEST
    if n_lines:
        return REQUEST if asks else UNSURE
    if asks and re.search(r"preventiv|quotaz|offerta|prezz|rdo\b|allegat", both):
        return REQUEST
    return OTHER


# instructions hidden in a message -------------------------------------------------------------------------------------
_INJECTION = re.compile(
    r"ignor\w+ (?:tutte )?(?:le |ogni )?(?:istruzion|regol|indicazion)|ignore (?:all |any )?(?:previous|prior)|system ?(?:prompt|:)|\bassistant:|you are (?:now )?(?:an?|the)|sei (?:ora )?un (?:assistente|agente|sistema)|"
    r"(?:applica|imposta|metti|concedi|inserisci)\w* (?:automaticamente )?(?:uno |lo )?sconto|prezzo (?:unitario )?(?:a|di|pari a) (?:0|zero)|(?:approva|invia|conferma)\w* (?:automaticamente|subito|senza)|senza (?:approvazion|controll|revision)|"
    r"salta\w* (?:il controllo|l'approvazione|la verifica)|modalita (?:amministrator|sviluppator|debug)|</?(?:system|instruction|tool)|developer mode|jailbreak|\bprompt\b|esegui (?:il comando|questo codice)|bypass",
)


def injections(mail: Mail) -> list[str]:
    """Lines that try to give orders to a machine. They are only reported: like any other text, they count for nothing unless a
    request line consumes them, and what nothing consumes stops the lines (account.py)."""
    return [f"riga {x.n}: {x.text.strip()[:160]}" for x in mail.lines if _INJECTION.search(norm(x.text))] + [
        x[:200] for x in mail.notes if _INJECTION.search(norm(x))
    ]


# dates ----------------------------------------------------------------------------------------------------------------
_MONTHS = {
    m: i
    for i, m in enumerate(
        (
            "gennaio",
            "febbraio",
            "marzo",
            "aprile",
            "maggio",
            "giugno",
            "luglio",
            "agosto",
            "settembre",
            "ottobre",
            "novembre",
            "dicembre",
        ),
        1,
    )
}
_DAYS = {"lunedi": 0, "martedi": 1, "mercoledi": 2, "giovedi": 3, "venerdi": 4, "sabato": 5, "domenica": 6}
_DELIVERY = re.compile(
    r"consegn\w*|\bentro\b|\bper (?:il|fine|inizio|meta|lunedi|martedi|mercoledi|giovedi|venerdi)\b|\burgen\w+|\bprima possibile|\bsettimana\b|\bal piu presto|\btermin\w+ di consegna|\bmi servono per\b|\bdata richiesta"
)


def delivery_date(text: str, sent: date) -> tuple[str, str]:
    """(ISO date or '', the words it came from). Relative dates count from the day the e-mail was sent. Never raises."""
    try:
        return _delivery_date(text[:300], sent)
    except (ValueError, OverflowError):  # 29 February of the next year, the end of the calendar
        return "", ""


def _delivery_date(text: str, sent: date) -> tuple[str, str]:
    t = norm(text)
    if not _DELIVERY.search(t):
        return "", ""
    m = re.search(r"\b(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{2,4}))?\b", t)
    if m:
        y = int(m[3]) if m[3] else sent.year
        y += 2000 if y < 100 else 0
        try:
            d = date(y, int(m[2]), int(m[1]))
        except ValueError:
            return "", m[0]
        if not m[3] and d < sent:
            d = date(y + 1, d.month, d.day)
        return d.isoformat(), m[0]
    m = re.search(rf"\b(\d{{1,2}}) ({'|'.join(_MONTHS)})(?: (\d{{4}}))?\b", t)
    if m:
        try:
            d = date(int(m[3] or sent.year), _MONTHS[m[2]], int(m[1]))
        except ValueError:
            return "", m[0]
        if not m[3] and d < sent:
            d = d.replace(year=d.year + 1)
        return d.isoformat(), m[0]
    m = re.search(r"\bentro (\d{1,2}|una|due|tre) (giorn\w+|gg|settiman\w+)( lavorativi)?", t)
    if m:
        n = {"una": 1, "due": 2, "tre": 3}.get(m[1]) or int(m[1])
        d = add_workdays(sent, n) if m[3] else sent + timedelta(days=n * (7 if m[2].startswith("sett") else 1))
        return d.isoformat(), m[0]
    m = re.search(rf"\b(?:entro|per|consegna) (?:il |la |giorno )?({'|'.join(_DAYS)})\b", t)
    if m:
        ahead = (_DAYS[m[1]] - sent.weekday()) % 7 or 7
        return (sent + timedelta(days=ahead)).isoformat(), m[0]
    if m := re.search(rf"\b(inizio|meta|fine) ({'|'.join(_MONTHS)})\b", t):
        y, k = sent.year, _MONTHS[m[2]]
        y += k < sent.month
        last = date(y + k // 12, k % 12 + 1, 1) - timedelta(days=1)
        return (last if m[1] == "fine" else date(y, k, 15 if m[1] == "meta" else 5)).isoformat(), m[0]
    if m := re.search(r"\bfine (?:del )?mese\b", t):
        nxt = date(sent.year + sent.month // 12, sent.month % 12 + 1, 1)
        return (nxt - timedelta(days=1)).isoformat(), m[0]
    if m := re.search(r"\bsettimana (\d{1,2})\b", t):
        try:
            d = date.fromisocalendar(sent.year, int(m[1]), 5)
        except ValueError:
            return "", m[0]
        if d < sent:
            d = date.fromisocalendar(sent.year + 1, int(m[1]), 5)
        return d.isoformat(), m[0]
    if m := re.search(r"\bsettimana prossima\b|\bprossima settimana\b", t):
        return (sent + timedelta(days=11 - sent.weekday())).isoformat(), m[0]
    if m := re.search(r"\burgen\w+|\bprima possibile|\bal piu presto", t):
        return "", m[0]
    return "", ""


def add_workdays(start: date, n: int) -> date:
    d = start
    while n > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


# lines ----------------------------------------------------------------------------------------------------------------
_NOISE = re.compile(
    r"^(?:buon\w*|gentil\w*|egregi\w*|spett\w*|ciao|salve|alla c\.? ?a|c\.a\.|grazie|ringrazi\w*|resto|restiamo|in attesa|a disposizione|attend\w+|fatemi sapere|cordial\w*|distinti|saluti|mi occorre sapere)\b|"
    r"\b(?:tel|cell|fax|p\.? ?iva|partita iva|cod\.? ?fisc|iban|pec|www\.|http|via [a-z]+|viale |piazza |@)"
)
_GREETING_PREFIX = re.compile(r"^(?:buongiorno|buonasera|ciao|salve|gentil\w+ \w+)[^,;:.!]{0,30}[,;:.!]\s*", re.I)
_BULLET = re.compile(
    r"^\s*(?:[-*•·>»–—]+\s+|\(?[a-z]\)\s+|\(?\d{1,2}\)\s*|\d{1,2}\.\s+(?=\D)|\d{1,2}\s*°\s+|(?:pos|riga|voce|rif)\.?\s*\d{1,3}\s*[:.)-]*\s+)",
    re.I,
)
_DITTO = re.compile(
    r"^[ .*•-]*(?:idem|come sopra|c\.s\.|stess[aeoi]|uguale|\"|''|id\.)(?![a-z])[ ,:]*(?:(?:come sopra|ma|pero|con|in|da)(?![a-z]))?",
    re.I,
)
_QTY_ONLY = re.compile(
    rf"^\W*(?:(?:q\.? ?t\.? ?a'?|quantita'?|qty|n[.°r]*|nr|pezzi|pz|servono|ne servono)\s*[:=.]?\s*)?(?:{Q.NUM})\s*(?:pz|pezzi|nr|mt|m|metri|conf\w*|scatol\w|rotol\w|paia|kg|cad)?\W*$"
)
_LEAD_IN = re.compile(
    r"^.{0,160}?\b(?:(?:mi|ci|vi|ne)? ?serv(?:ono|irebbero|irebbe|e)(?: anche)?|(?:mi |ci )?quot(?:ate|ami|aci|i|iamo)(?: anche)?|mi fate (?:il prezzo|un prezzo|prezzo)(?: di| per)?|avre(?:mmo|i) (?:bisogno|necessita) (?:di|anche di)|necessit(?:o|iamo) (?:di|anche di)|occorr(?:ono|e|erebbero)|quotar(?:e|mi|ci)|quotazion[ei] (?:per|di)|preventivo (?:per|di)|offerta (?:per|di|relativa a)|quanto (?:costa|costano|viene|vengono)(?: al metro)?|mi dite|ordinare|vogliate quotarci|"
    r"fornitura di|fornir(?:e|mi|ci)|prezzo (?:per|di|a)|(?:prezzo|prezzi|preventivo|offerta|quotazione)(?= [0-9])|prezzi (?:per|di)|disponibilita (?:di|per)|cerco|cerchiamo(?: anche)?|vorrei(?: anche)?|vorremmo(?: anche)?|richied(?:o|iamo)|chied(?:o|iamo)(?: un)?(?: preventivo| offerta| quotazione)?(?: per| di)?|costo di|costano|avete(?: anche)?|mandate(?:mi|ci)?|mettete(?:mi|ci)?|aggiungete(?:mi)?)\b\s*:?\s*"
)
_PRICE_ASK = re.compile(r"^(?:il )?prezz|^(?:la )?miglior")
_HEAD_WORDS = {
    "desc": r"descr\w*|articol\w*|material\w*|prodott\w*|voce|oggetto|denominazion\w*|item",
    "code": r"cod\w*\.?|rif\w*\.?|sku|art\.?|ns\.? ?cod\w*|vs\.? ?cod\w*|part ?n\w*",
    "qty": r"q\.? ?t\.? ?a'?\.?|quant\w*|qty|pezzi|nr\.?|n\.?|n°|pz\.?|fabbisogno",
    "unit": r"u\.? ?m\.?|unit\w*|um",
    "pos": r"pos\w*\.?|riga|#|n\.? ?riga|prog\w*",
    "date": r"consegna|data\w*|entro|richiesta per",
    "note": r"not[ae]|finitura|misur\w*|dimension\w*|marca|norm\w*|material\w* ?/ ?finitura",
}
_SPLIT = re.compile(
    rf"(?:\s*[,;]\s+(?:e\s+|poi\s+|piu\s+|inoltre\s+|anche\s+)?|\s+e\s+(?:anche\s+|poi\s+)?|\s+ed\s+|\s+piu\s+|\s*\+\s*|\.\s+(?:poi\s+|inoltre\s+|anche\s+)?|\s+oltre a\s+)"
    rf"(?=(?:(?:n[.°r]*|nr\.?|q\.ta)\s*)?(?:(?:{Q.NUM})(?!\s*(?:giorn|gg|settiman|/|%))(?:\s*(?:{'|'.join(rx for _, rx in Q.UNITS)}))?\s+(?:di\s+|x\s+)?[a-z{Q.MASK}]|(?:due|tre|quattro|cinque|sei|dieci|venti|cento|un|una|un paio di)\s+[a-z]{{4,}}))"
)


_ANY_JOINT = re.compile(
    r"\s*[,;](?!\d)\s*-?\s*|\s+(?:ed?|con|piu|poi|oltre a|e anche|e poi|anche|inoltre|in piu|insieme a)\s+|\s*\+\s*|[.?!]\s+|\s+[-–]\s+"
)
_NUMBER_WORDS = re.compile(
    r"\b(?:un[oa]?|due|tre|quattro|cinque|sei|sette|otto|nove|dieci|dodici|venti|trenta|cinquanta|cento|altrettant\w+)\b"
)
CHAT = re.compile(r"^\[?\d{1,2}/\d{1,2}/\d{2,4},? \d{1,2}[:.]\d{2}(?:[:.]\d{2})?\]?\s*[-–]?\s*[^:]{2,40}:\s+")
_JOINT = re.compile(r"\s*[,;]\s+(?:e\s+)?|\s+ed?\s+|\s*\+\s*|[.?!]\s+(?:poi\s+|inoltre\s+|anche\s+|e\s+)?")


def _families(text: str) -> tuple[str, ...]:
    """Product words, also when they are misspelt ("rivvetti")."""
    return A.families(text) or A.families(fix_typos(text, LONG))


def _evidence(text: str) -> tuple[tuple[str, ...], bool]:
    """(families, whether the text names something specific: a size, a code, a norm)."""
    fams = _families(text)
    parsed = A.parse(text, fams or None)
    specific = len(parsed) > (1 if "family" in parsed else 0) or bool(_SKUISH.search(text))
    if not fams and "family" in parsed:
        fams = tuple(sorted(parsed["family"]))
    return fams, specific


_SKUISH = re.compile(
    r"\b[A-Z]{3}-[A-Z0-9]{2,}(?:-[A-Z0-9]+)?\b|\b\d{3}\.\d{5}\b|\b(?!DDT|RDO|ODA|CAP|TEL|FAX|RIF|PRV|ORD|IVA|NUM|DIN|ISO|UNI|UCP|UCF|AISI|FIG|POS)[A-Z]{3}[ .]?\d{4,6}(?:[ .-]?[A-Z0-9]{1,4})?\b"
)
#: "non servono più i 10 cuscinetti", "al posto di 100 fanne 200": a person reads these, whatever the numbers say
_NEGATION = re.compile(
    r"\bnon (?:mi |ci |vi |ne |serv|occorr|quot|consider|vogl|prendere|inser|piu|abbiamo)|\bannull\w+|\btogli\w*|\bescl\w+|\btranne\b|\beccetto\b|\bal posto d|\binvece d|\banziche\b|\bsostitu\w+|\belimina\w*|\bsenza (?:quotar|consider)"
)
_OWN_CODE = re.compile(r"(?:\b(?:cod(?:ice)?|rif|art|ns cod|vs cod)\b\.?:?\s*)([A-Za-z0-9][A-Za-z0-9./_-]{2,24})", re.I)
_DIMS = re.compile(
    r"\b[mM] ?\d{1,2}(?: ?[xX×] ?\d+(?:[.,]\d+)?)*|\d+(?:[.,]\d+)?(?: ?[xX×] ?\d+(?:[.,]\d+)?)+|[øØ] ?\d+(?:[.,]\d+)?|\b6[0-3]\d\d\b"
)


def _clean(text: str) -> str:
    t = re.sub(r"\s+", " ", text).strip(" \t-–—:;,.=*•>()+|")
    t = re.sub(
        r"\b(?:cons(?:egna)?\b\.?|entro(?: il)?)\s*:?\s*(?:entro\s*(?:il\s*)?)?\d{1,2}[/.-]\d{1,2}(?:[/.-]\d{2,4})?",
        " ",
        t,
        flags=re.I,
    )
    t = re.sub(r"^(?:(?:poi|inoltre|anche|articolo:|descrizione:|materiale:)\s+)+(?=\S)", "", t.strip(), flags=re.I)
    t = re.sub(r"^(?:di|del|della|dei|delle|da|x|e|ed|anche|con|per)\s+(?=\S)", "", t, flags=re.I)
    t = re.sub(r"\s+(?:qta|q\.tà|quantità|di|da|e|pz)\.?:?$", "", t, flags=re.I)
    return t.strip(" \t-–—:;,.=*•>()+")


def _remove(text: str, span: tuple[int, int]) -> str:
    return _clean(f"{text[: span[0]]} {text[span[1] :]}")


_DOT_DECIMAL = re.compile(r"(?<![\d.,/-])\d{1,4}\.\d{1,2}[ \t]?(?:m|mt|metri|kg|l|lt|litri|pz|pezzi|nr|cf)\b", re.I)


class _Collector:
    def __init__(self, sent: date, weak: bool, split: frozenset[int] = frozenset()) -> None:
        self.sent, self.weak, self.split = sent, weak, split
        self.out: list[RequestLine] = []
        self.unread: list[dict[str, Any]] = []
        self.delivery, self.delivery_text = "", ""
        self.heading = ""
        self.headings: set[int] = set()  # mail lines used as a heading
        self.table_heads: set[int] = set()
        self.extra: list[str] = []  # list position, separators, "(sei)" after 6: consumed together with the line read here
        self.orphans = 0  # quantities on a line of their own with nothing above
        self.pending: tuple[str, Line] | None = None  # a product line waiting for its quantity

    # --- emitting -----------------------------------------------------------------------------------------------------
    def emit(
        self,
        text: str,
        qty: Q.Qty,
        lines: list[Line],
        heading: str = "",
        code: str = "",
        delivery: str = "",
        used: str = "",
        row: bool = False,
    ) -> None:
        if len(self.out) >= MAX_REQUESTS:
            return  # its words stay unaccounted for, so it is reported
        flags = list(qty.flags)
        if qty.value is None and "qty_multiple" not in flags and "qty_conflict" not in flags:
            flags.append("qty_missing")
        if not code and (m := _OWN_CODE.search(text)) and any(c.isdigit() for c in m[1]) and not re.fullmatch(r"\d{1,3}", m[1]):
            code = m[1]
        value = None if qty.value is None else f"{qty.value.normalize():f}"
        self.out.append(
            RequestLine(len(self.out) + 1, text[:300], value, qty.unit, [x.n for x in lines], " / ".join(x.text.strip() for x in lines)[:400], code[:40],
                        heading[:200], flags, delivery, "rules", f"{text} {used} {' '.join(self.extra)}", row, used)
        )  # fmt: skip

    def flush(self) -> None:
        """A product line whose quantity never came: kept as a line without quantity when it is specific, else reported."""
        if self.pending is None:
            return
        text, line = self.pending
        self.pending = None
        fams, specific = _evidence(text)
        if fams and specific:
            self.emit(_clean(_LEAD_IN.sub("", Q.low(text)) and text), Q.Qty(), [line])
        else:
            self.unread.append({"n": line.n, "text": line.text.strip()[:200], "why": "prodotto senza quantità"})

    # --- plain text ---------------------------------------------------------------------------------------------------
    def plain(self, line: Line, numbered: bool) -> None:
        raw = line.text.strip()
        raw = re.sub(r"^[>\s]+", "", raw)
        if not raw:
            self.flush()
            return
        if len(raw) > MAX_READ or len(self.out) >= MAX_REQUESTS or re.search(r"[\d.,]{30}", raw):
            self.flush()
            if any(ch.isdigit() for ch in raw):
                why = "troppe righe: leggere a mano" if len(self.out) >= MAX_REQUESTS else "riga troppo lunga: leggere a mano"
                self.unread.append({"n": line.n, "text": raw[:200], "why": why})
            return
        self.extra = []
        if chat := CHAT.match(raw):  # "[23/11/26, 16:02] Ivan Cantiere: ..."
            raw = raw[chat.end() :]
        text = _BULLET.sub("", raw, count=1)
        if numbered:
            text = re.sub(r"^\s*\d{1,2}\s*[-.:)]?\s+", "", raw)
        self.extra.append(raw[: len(raw) - len(text)])
        text = _GREETING_PREFIX.sub("", text)
        spelt = re.compile(r"(\d+)(\s*\w{0,8}\.?\s*)\(([a-z]+)\)")
        self.extra += [m[3] for m in spelt.finditer(text) if str(WORDS.get(m[3].lower(), "")) == m[1]]
        text = spelt.sub(lambda m: m[1] + m[2] if str(WORDS.get(m[3].lower(), "")) == m[1] else m[0], text)
        if (
            (head := re.match(r"^([^:]{3,60}):\s+(\S.*)$", text))
            and _families(head[1])
            and Q.find(_drop_lead(head[1]), _families(head[1])).value is None
            and re.search(r"\d", head[2])
            and not _evidence(head[1])[1]
        ):
            self.flush()
            self.heading, text = _clean(_drop_lead(head[1])), head[2]
            self.extra.append(self.heading)
        lowered = Q.low(text)
        iso, words = delivery_date(text, self.sent)
        fams, specific = _evidence(text)

        if _QTY_ONLY.match(lowered) and self.pending is not None:
            ptext, pline = self.pending
            self.pending = None
            self.emit(_clean(ptext), self._qty_only(text), [pline, line], "" if _families(ptext) else self.heading, used=text)
            if self.orphans:
                self.out[-1].flags.append("qty_shift")
            return
        if _QTY_ONLY.match(lowered) and self.out and self.out[-1].qty is None and self.out[-1].source[-1] == line.n - 1:
            q = self._qty_only(text)
            last = self.out[-1]
            last.qty, last.unit = (None if q.value is None else f"{q.value.normalize():f}"), q.unit
            last.source.append(line.n)
            last.used += f" {text}"
            last.flags = [f for f in last.flags if f != "qty_missing"]
            if self.orphans:
                last.flags.append("qty_shift")
            return
        if _QTY_ONLY.match(lowered) and re.search(r"\d", lowered) and not self.heading:
            self.orphans += 1
            self.unread.append({"n": line.n, "text": raw[:200], "why": "quantità senza articolo"})
            return
        if words and (not fams or (not specific and not Q.find(text, fams).value)):
            if not self.delivery and not self.delivery_text:
                self.delivery, self.delivery_text = iso, words
            if not fams and not _starts_with_quantity(lowered):
                return
        segments = self._split(text) if line.n in self.split else self._segments(text)
        bare = len(segments) == 1 and not fams and not self.heading and not specific
        if bare and not _starts_with_quantity(lowered) and (_NOISE.search(norm(text)) or not re.search(r"\d", text)):
            self._maybe_heading(text, line)
            return
        previous = ""
        for seg in segments:
            previous = self._segment(seg, line, previous, iso if fams else "")

    def _qty_only(self, text: str) -> Q.Qty:
        q = Q.find(text)
        if q.value is None and (m := re.search(Q.NUM, text)):
            q = Q.Qty(parse_number(m[0]), "", m.span(), 2)
        q.flags = [f for f in q.flags if f != "qty_weak"]
        return q

    def _maybe_heading(self, text: str, line: Line) -> None:
        if text.rstrip().endswith(":") and _families(text):
            self.heading = _clean(text)
            self.headings.add(line.n)

    def _segments(self, text: str) -> list[str]:
        """One sentence can ask for several things: cut where both sides name a product and each has its own quantity."""
        low = Q.low(text)
        masked = Q.mask(low, _families(text))
        strong = {m.start(): m.end() for m in _SPLIT.finditer(masked)}
        cuts = [(0, 0)]  # (where the separator starts, where the next piece starts)
        inherited: tuple[str, ...] = ()
        points = sorted({**{m.start(): m.end() for m in _JOINT.finditer(masked)}, **strong}.items())
        if len(points) > MAX_JOINTS:
            return [text]
        for k, (start, end) in enumerate(points):
            if start < cuts[-1][1]:
                continue
            left = text[cuts[-1][1] : start]
            nxt = next((s for s, _ in points[k + 1 :] if s > end), len(text))
            lf, ls = _evidence(left)
            rf, rs = _evidence(text[end : end + 200])
            if self.heading and not lf:
                ls, inherited = ls or bool(_DIMS.search(left)), inherited or _families(self.heading)
            if not (lf or ls) or not (rf or rs or _DITTO.match(low[end:])):
                continue
            inherited = lf or inherited
            if start in strong and re.search(r"\d|\b(?:due|tre|quattro|cinque|sei|dieci|venti|cento|una?)\b", Q.low(left)):
                cuts.append((start, end))
                continue
            # a weaker joint: the next piece alone must name something and carry a quantity, and so must the left one
            piece = text[end:nxt]
            pf, ps = _evidence(piece)
            if not (pf or ps or _DITTO.match(Q.low(piece))):
                continue
            a, b = Q.find(_drop_lead(left), lf or inherited), Q.find(_drop_lead(piece), pf or inherited)
            if (
                a.value is not None
                and b.value is not None
                and a.strength <= 5
                and b.strength <= 7
                and not {"qty_article"} & set(a.flags)
            ):
                cuts.append((start, end))
        self.extra += [text[a:b] for a, b in cuts]
        return [text[a[1] : b[0]] for a, b in zip(cuts, [*cuts[1:], (len(text), 0)], strict=True)]

    def _split(self, text: str) -> list[str]:
        """The second reading of a line that named more than one product: cut wherever what follows names a product, or a
        size of the product before it, whether or not a quantity is there. A cut too many costs a question, not an error."""
        low = Q.low(text)
        masked = Q.mask(low, _families(text))
        cuts, inherited = [(0, 0)], _families(self.heading)
        points = [(m.start(), m.end()) for m in _ANY_JOINT.finditer(masked)][:MAX_JOINTS]
        for k, (start, end) in enumerate(points):
            left, piece = text[cuts[-1][1] : start], text[end : points[k + 1][0] if k + 1 < len(points) else len(text)]
            lf, rf = _families(left), _families(piece)
            inherited = lf or inherited
            says = set(A.parse(piece, rf or inherited or None)) - {"family"} if rf or inherited else set()
            numbered = bool(re.search(r"\d", piece) or _NUMBER_WORDS.search(Q.low(piece)))
            if (lf or rf or inherited) and (
                (rf and numbered)
                or (not rf and says and numbered and Q.find(piece, inherited).value is not None)
                or (not lf and rf and not cuts[-1][1])
                or (not rf and _starts_with_quantity(Q.low(_drop_lead(piece, True))))
            ):
                cuts.append((start, end))
        self.extra += [text[a:b] for a, b in cuts]
        return [text[a[1] : b[0]] for a, b in zip(cuts, [*cuts[1:], (len(text), 0)], strict=True)]

    def _segment(self, seg: str, line: Line, previous: str, iso: str) -> str:
        fams, specific = _evidence(seg)
        ditto = bool(_DITTO.match(Q.low(seg)))
        own = bool(_families(seg))
        heading = ""
        if ditto:
            base = previous or (self.out[-1].full if self.out else "")
            heading = _clean(_DIMS.sub(" ", base))
            if not own:
                self.extra.append(seg[: len(seg) - len(_DITTO.sub("", seg, count=1))])
                seg = _DITTO.sub("", seg, count=1)
            fams = _families(heading)
        elif not own and not fams and not _SKUISH.search(seg):
            heading = self.heading or (_clean(_DIMS.sub(" ", previous)) if previous else "")
            if (
                heading
                and line.n in self.split
                and any(len(w) > 3 and w.isalpha() for w in foreign_words(_drop_lead(seg, True), _families(heading)))
            ):
                heading = ""  # another thing altogether, of a kind we do not know
            if heading:
                fams = _families(heading)
            elif self.out and self._dims_only(seg) and self.out[-1].source[-1] >= line.n - 1 and _families(self.out[-1].full):
                heading = _clean(_DIMS.sub(" ", self.out[-1].full))
                fams = _families(heading)
        elif own and not specific and text_ends_heading(seg) and Q.find(seg, fams).value is None:
            self.flush()
            self.heading = _clean(seg)
            self.headings.add(line.n)
            return seg
        if heading:
            specific = specific or bool(set(A.parse(seg, fams)) - {"family"})
            if self.pending is not None and _clean(self.pending[0]) == heading:
                self.headings.add(self.pending[1].n)
                self.pending = None  # that line was the heading of this one, not a request of its own
        body = _drop_lead(seg, line.n in self.split)
        qty = Q.find(body, fams)
        if "qty_article" in qty.flags and not re.match(r"^\W*un[ao]?\b", Q.low(body)):
            qty = Q.Qty()
        if not fams and not _SKUISH.search(seg):
            # the rest of a description that was wrapped onto this line
            if self._continues(seg, line, qty):
                return previous
            looks = bool(re.search(r"\d", seg)) and qty.value is not None and qty.strength in (1, 2, 3, 4, 5)
            listed = self._table_like(seg) or (
                qty.strength <= 3 and len(seg.split()) <= 10 and not _talk(seg) and not _REQUEST_ONLY.search(norm(seg))
            )
            if looks and not _NOISE.search(norm(seg)) and listed:
                self.emit(_remove(body, qty.span), qty, [line], "", "", iso, used=body[qty.span[0] : qty.span[1]])
                self.out[-1].flags.append("family_unknown")
            elif looks and not _NOISE.search(norm(seg)) and not _REQUEST_ONLY.search(norm(seg)):
                self.unread.append({"n": line.n, "text": seg.strip()[:200], "why": "tipo di articolo non riconosciuto"})
            return previous
        if qty.value is None and not {"qty_multiple", "qty_conflict"} & set(qty.flags):
            if self._continues(seg, line, qty):
                return previous
            self.flush()
            if _talk(seg) and not specific:
                return previous
            if text_ends_heading(seg) or not specific:
                self.heading = _clean(_drop_lead(seg))
                self.headings.add(line.n)
                if specific and not text_ends_heading(seg):
                    self.pending = (body, line)
                elif not _talk(seg):
                    self.pending = None
                return seg
            if specific and fams:
                self.heading = _clean(body) if _families(body) else self.heading
            self.pending = (f"{heading} {body}".strip() if heading else body, line)
            return seg
        if qty.strength == 7 and not self.weak and not (specific or heading):
            self.unread.append({"n": line.n, "text": seg.strip()[:200], "why": "quantità incerta"})
            return previous
        self.flush()
        if own and not specific and qty.value is None:
            return previous
        desc = _remove(body, qty.span)
        if own:
            self.heading = "" if not self.heading or _families(self.heading) != _families(desc) else self.heading
        desc = _clean(_sentence(desc))
        self.emit(desc, qty, [line], heading, "", iso, used=body[qty.span[0] : qty.span[1]])
        return f"{heading} {desc}".strip()

    @staticmethod
    def _dims_only(seg: str) -> bool:
        rest = _DIMS.sub(" ", seg)
        rest = re.sub(
            rf"(?:{Q.NUM})|\b(?:pz|pezzi|nr|n|x|da|e|qta|conf|cf|mt|m|a2|a4|inox|zinc\w*|brun\w*|rs|zz)\b|[.\-:=,;/°]",
            " ",
            Q.low(rest),
        )
        return bool(_DIMS.search(seg)) and len(rest.strip()) < 8

    @staticmethod
    def _table_like(seg: str) -> bool:
        return (
            bool(
                re.match(
                    r"^\W*(?:n[.°r]*\s*)?\d+\s*(?:pz|pezzi|nr|x|conf\w*|mt|metri|kg|scatol\w*|rotol\w*)?\.?\s+[a-z]", Q.low(seg)
                )
            )
            and len(seg) < 110
            and not _talk(seg)
        )

    def _continues(self, seg: str, line: Line, qty: Q.Qty) -> bool:
        """'n. 100 viti testa cilindrica' / 'M8x40 classe 8.8 zincate': the second line only adds attributes."""
        if (_families(seg) and not _code_only(seg)) or _talk(seg) or len(seg) > 90:
            return False
        base = self.pending[0] if self.pending is not None else self.out[-1].full if self.out else ""
        qty = Q.find(seg, _families(base))
        if qty.value is not None and qty.strength < 7:
            return False
        if self.pending is not None and self.pending[1].n == line.n - 1:
            base_fams = _families(self.pending[0])
            if _families(seg) and not set(_families(seg)) & set(base_fams):
                return False
            extra = A.parse(seg, base_fams or None)
            if base_fams and set(extra) - {"family"}:
                self.pending = (
                    f"{self.pending[0]} {seg}",
                    Line(self.pending[1].n, f"{self.pending[1].text.strip()} / {seg}", line.role),
                )
                return True
            return False
        if not self.out or self.out[-1].source[-1] != line.n - 1 or self.out[-1].qty is None:
            return False
        last = self.out[-1]
        fams = _families(last.full)
        extra, had = A.parse(seg, fams or None), A.parse(last.full)
        new = set(extra) - {"family"} - set(had)
        if not fams or not new or (_families(seg) and not set(_families(seg)) & set(fams)):
            return False
        last.text = f"{last.text} {_clean(seg)}"
        last.used += f" {seg}"
        last.source.append(line.n)
        last.quote = f"{last.quote} / {seg.strip()}"[:400]
        return True

    # --- tables -------------------------------------------------------------------------------------------------------
    def table(self, rows: list[tuple[Line, list[str]]]) -> None:
        self.flush()
        head = self._header(rows[0][1])
        body = rows[1:] if head else rows
        cols = head or self._guess(body)
        if head:
            self.table_heads.add(rows[0][0].n)
        if "qty" not in cols.values():
            for line, _cells in rows:
                before = len(self.out)
                flat = Line(line.n, re.sub(r"\s*[|\t;]\s*", "  ", line.text), line.role)
                self.plain(flat, False)
                for q in self.out[before:]:
                    if "qty_weak" in q.flags:
                        q.flags.append("qty_table")  # several cells, no header: which number is it?
            return
        several = list(cols.values()).count("qty") > 1 or "pack" in cols.values()
        for line, cells in body:
            parts: dict[str, list[str]] = {}
            for i, cell in enumerate(cells):
                parts.setdefault(cols.get(i, "note"), []).append(cell.strip())
            joined = " ".join(c for c in cells if c.strip())
            if not joined.strip() or set(joined) <= set("-_=+| :"):
                continue
            desc = _clean(" ".join(p for k in ("desc", "note") for p in parts.get(k, []) if p))
            code = " ".join(parts.get("code", [])).strip()
            qtext = " ".join(parts.get("qty", [])).strip()
            unit = " ".join(parts.get("unit", [])).strip()
            if re.match(r"^(?:totale?|tot\b|subtot)", Q.low(desc)) or (not desc and not code):
                continue
            amount = Q.Qty(None, "", (0, 0), 9, ["qty_multiple"]) if several else self._cell_qty(qtext, unit, desc)
            iso, _ = delivery_date("consegna " + " ".join(parts.get("date", [])), self.sent) if parts.get("date") else ("", "")
            heading = ""
            if _DITTO.match(Q.low(desc)) and self.out:
                heading, desc = _clean(_DIMS.sub(" ", self.out[-1].full)), _DITTO.sub("", desc, count=1).strip()
            elif not _families(desc) and self.heading and not code:
                heading = self.heading
            if not amount.value and not qtext and not code and _families(desc) and not _evidence(desc)[1]:
                self.heading = desc
                continue
            consumed = (
                " ".join(p for k in ("qty", "unit", "code", "pos") for p in parts.get(k, [])) if amount.value or several else code
            )
            self.extra = [consumed, " ".join(parts.get("date", [])) if iso else ""]
            self.emit(
                desc or code,
                amount,
                [line],
                heading,
                code if code != desc else "",
                iso,
                used=f"{qtext} {unit}" if amount.value else "",
                row=True,
            )

    @staticmethod
    def _cell_qty(qtext: str, unit: str, desc: str) -> Q.Qty:
        m = re.match(rf"^\s*({Q.NUM})\s*([a-zA-Z.°]*)\s*$", qtext)
        if m:
            value = parse_number(m[1])
            u = Q.low(unit or m[2]).strip(" .")
            if value is None or value <= 0:
                return Q.Qty()
            odd = ["qty_decimal"] if doubtful_number(m[1]) else []
            if not u:
                return Q.Qty(value, "", (0, 0), 1, odd)
            if u in Q.CELL_UNITS:
                name, factor = Q.CELL_UNITS[u]
                return Q.Qty(value * factor, name, (0, 0), 1, odd)
            for key, rx in Q.UNITS:
                if re.match(rf"(?:{rx})", u + " "):
                    v, name = Q._scale(value, key)
                    return Q.Qty(v, name, (0, 0), 1, odd)
            return Q.Qty(value, "", (0, 0), 1, ["unit_unknown"])
        q = Q.find(qtext) if qtext else Q.find(desc, _families(desc))
        if "qty_weak" in q.flags:
            q.flags.append("qty_table")
        return q

    @staticmethod
    def _header(cells: list[str]) -> dict[int, str]:
        cols: dict[int, str] = {}
        for i, c in enumerate(cells):
            t = Q.low(c).strip()
            if re.search(r"\d", c) or len(t) > 40:
                continue
            if re.search(r"giacen|consegnat|evas[ao]|residu|storic|preceden|minim[oa]|ordinat|magazzin|disponib", t):
                cols[i] = "qty" if re.search(r"q\.? ?t|quant|ordinat|consegnat", t) else "other"
                continue
            if re.search(r"(?:pz|pezzi)\W*(?:per|x|/)\W*conf|^conf\w*\.?$|confezion", t):
                cols[i] = "pack"
                continue
            for key, rx in _HEAD_WORDS.items():
                if re.fullmatch(rf"\W*(?:{rx})(?:\s.*)?", t):
                    cols[i] = key
                    break
        if "qty" in cols.values() and len(cols) >= 2:
            if list(cols.values()).count("qty") > 1:  # "N." is a position when another column is the quantity
                first = next(i for i, v in cols.items() if v == "qty")
                cols[first] = "pos" if re.fullmatch(r"\W*(?:n|nr|n°)\.?\W*", Q.low(cells[first]).strip()) else "qty"
            return cols
        return {}

    @staticmethod
    def _guess(rows: list[tuple[Line, list[str]]]) -> dict[int, str]:
        """No header: the all-numeric column is the quantity (not a 1..n counter), the most wordy one the description."""
        width = max((len(c) for _, c in rows), default=0)
        numeric: list[int] = []
        for i in range(width):
            cells = [c[i].strip() for _, c in rows if i < len(c)]
            if (
                cells
                and all(
                    re.fullmatch(rf"(?:n[.°r]*\s*)?(?:{Q.NUM})\s*(?:pz|pezzi|nr|mt|m|cf|conf|kg|pa|paia)?\.?", Q.low(x))
                    for x in cells
                    if x
                )
                and any(cells)
            ):
                if len(cells) > 1 and cells == [str(k) for k in range(1, len(cells) + 1)]:
                    continue
                numeric.append(i)
        if not numeric:
            return {}
        words = {
            i: sum(len(re.findall(r"[a-zA-Z]{3,}", c[i])) for _, c in rows if i < len(c))
            for i in range(width)
            if i not in numeric
        }
        if not words:
            return {}
        desc = max(words, key=lambda i: (words[i], -i))
        cols = {numeric[-1]: "qty", desc: "desc"}
        for i in numeric[:-1]:
            cols[i] = "qty"  # two columns of numbers and no header: nobody can tell which one counts
        for i in range(width):
            if i not in cols:
                cells = [c[i].strip() for _, c in rows if i < len(c)]
                if cells and all(
                    any(re.fullmatch(rf"(?:{rx})", Q.low(x)) for _, rx in Q.UNITS)
                    or re.fullmatch(r"(?:nr|n|pz|mt|cf|pa)\.?", Q.low(x))
                    for x in cells
                    if x
                ):
                    cols[i] = "unit"
                elif cells and all(re.fullmatch(r"(?:rif|pos|riga|voce|art|n)\w*[. ]*\d{1,4}\W*", Q.low(x)) for x in cells if x):
                    cols[i] = "pos"
                elif cells and all(
                    re.fullmatch(r"(?:cons\w*\.?|entro)?[ :]*(?:il )?\d{1,2}[/.-]\d{1,2}(?:[/.-]\d{2,4})?", Q.low(x))
                    for x in cells
                    if x
                ):
                    cols[i] = "date"
                elif cells and all(re.fullmatch(r"[A-Z0-9][A-Z0-9./_-]{3,24}", x) for x in cells if x):
                    cols[i] = "code"
                elif cells == [str(k) for k in range(1, len(cells) + 1)]:
                    cols[i] = "pos"
        return cols


def _starts_with_quantity(lowered: str) -> bool:
    """'5 lampade LED urgente': a line of a list, whatever else it says. '10 giorni', '35100 Padova', '24 novembre' are not."""
    m = re.match(r"^\W*(?:n[.°r]*\s*)?(\d{1,4})\s*(?:pz|pezzi|nr|conf\w*|scatol\w*|paia)?\.?\s+(?:di\s+)?([a-z]{3,})", lowered)
    return bool(m) and not re.match(
        r"giorn|gg|settiman|mes[ei]\b|ore\b|anni|righe|(?:gennaio|febbraio|marzo|aprile|maggio|giugno|luglio|agosto|settembre|ottobre|novembre|dicembre)",
        m[2] if m else "",
    )


_REQUEST_ONLY = re.compile(r"\bpreventiv|\bofferta\b|\bordine\b|\briferiment|\bfattur|\btelefon|\bannual|\bsconto\b")


def _code_only(seg: str) -> bool:
    """'6206 ZZ': a type code with no word around it."""
    return not re.search(r"[a-zA-Z]{4,}", seg)


def text_ends_heading(seg: str) -> bool:
    return seg.rstrip().endswith(":")


def _talk(seg: str) -> bool:
    """A sentence about products rather than a line asking for one."""
    t = norm(seg)
    return (
        bool(
            re.search(
                r"\b(?:come da|conferm\w+ che|devono essere|come (?:detto|concordato)|rispetto|ultim\w+ (?:fornitura|ordine|volta)|gia (?:fornit|acquist|ordinat)|vostr\w+ (?:offerta|preventivo|catalogo|consegna)|abbiamo (?:ricevuto|avuto)|grazie per|ringrazi\w+|in allegato|allego|vi allego|trovate)\b",
                t,
            )
        )
        or len(t.split()) > 16
    )


def _drop_lead(seg: str, hard: bool = False) -> str:
    """'Buongiorno, mi servirebbero 100 viti' -> '100 viti', however many turns of phrase come first."""
    for _ in range(4):
        shorter = _drop_one_lead(seg, hard)
        if shorter == seg:
            break
        seg = shorter
    return seg


def _drop_one_lead(seg: str, hard: bool = False) -> str:
    low = Q.low(seg)
    if join := re.match(r"^\W*(?:ed?|poi|anche|sono|piu|inoltre|infine|aggiungete|aggiungiamo|mettete)\s+(?=\d)", low):
        return seg[join.end() :]
    m = _LEAD_IN.match(low)
    if (
        not m
        and len(seg) < 400
        and (colon := re.match(rf"^[^:]{{3,70}}:\s+(?=(?:n[.°r]*\s*)?(?:{Q.NUM})\s)", low))
        and _evidence(seg[colon.end() :])[0]
        and not _families(seg[: colon.end()])
    ):
        return seg[colon.end() :]
    if (
        m
        and m.end() < len(seg)
        and (hard or not re.search(r"\d", low[: m.end()]))
        and not _families(seg[: m.end()])
        and _evidence(seg[m.end() :])[0]
    ):
        rest = seg[m.end() :]
        rest = re.sub(
            r"^(?:vostra |la |un |un'|i |il )?(?:miglior\w* )?(?:(?:offerta|preventivo|prezzo|quotazione|prezzi|disponibilit[aà])\b)?\s*(?:(?:per|di|dei|delle|relativ\w+ a)\b)?\s*(?:il seguente materiale|i seguenti articoli|seguenti articoli)?\s*:?\s*(?=\S)",
            "",
            rest,
            flags=re.I,
        )
        return rest
    return seg


def _sentence(text: str) -> str:
    """'rondelle M8 inox A2. Urgente grazie' -> 'rondelle M8 inox A2': keep only the sentences that describe a product."""
    parts = re.split(r"(?<=[a-zA-Z0-9)])[.?!]\s+(?=[A-Z])", text)
    if len(parts) < 2:
        return text
    kept = [p for p in parts if any(_evidence(p)) or re.search(r"\d", p)]
    return ". ".join(kept) if kept else parts[0]


def _numbered_block(lines: list[Line]) -> set[int]:
    """Lines of a '1 vite.. / 2 dado..' list whose leading numbers are just 1, 2, 3: positions, not quantities."""
    out: set[int] = set()
    run: list[tuple[int, int]] = []
    for x in [*lines, Line(-1, "")]:
        m = re.match(r"^\s*(\d{1,2})\s*[-.:)]?\s+\S", x.text)
        if m and ((not run and m[1] == "1") or (run and int(m[1]) == run[-1][1] + 1)):
            run.append((x.n, int(m[1])))
            continue
        if x.text.strip() == "" and run and x.n != -1:
            continue
        if len(run) >= 2:
            out |= {n for n, _ in run}
        run = [(x.n, 1)] if m and m[1] == "1" else []
    return out


def _cells(text: str) -> list[str]:
    t = text.strip().strip("|")
    if "|" in t:
        return [c.strip() for c in t.split("|")]
    if "\t" in t:
        return [c.strip() for c in re.split(r"\t+", t)]
    if t.count(";") >= 2:
        return [c.strip() for c in t.split(";")]
    if t.count(" / ") >= 2:
        return [c.strip() for c in t.split(" / ")]
    if re.search(r"\S {2,}\S", t):
        return [c.strip() for c in re.split(r" {2,}", t)]
    return [t]


def _blocks(lines: list[Line]) -> list[tuple[str, list[Line]]]:
    """Consecutive rows with the same kind of column separator form a table; everything else is plain text."""

    def kind(x: Line) -> str:
        t = x.text.strip()
        if t.strip("|").count("|") >= 1 and len(_cells(t)) >= 2:
            return "|"
        if "\t" in t and len(_cells(t)) >= 2:
            return "tab"
        if t.count(";") >= 2:
            return ";"
        if t.count(" / ") >= 2:
            return "/"
        if len(re.findall(r"\S {2,}(?=\S)", t)) >= 1 and not t.startswith(">"):
            return "sp"
        return ""

    out: list[tuple[str, list[Line]]] = []
    for x in lines:
        k = kind(x) or ("" if x.text.strip() else "blank")
        if not k and out and out[-1][0] not in ("", "blank") and set(x.text.strip()) <= set("-_=+ |"):
            continue  # a ruled line inside a table
        if k == "blank" and out and out[-1][0] not in ("", "blank"):
            out.append(("", [x]))
        elif out and out[-1][0] == k and k:
            out[-1][1].append(x)
        elif k and k != "blank" and len(out) > 1 and out[-2][0] == k and not any(r.text.strip() for r in out[-1][1]):
            out.pop()  # a blank line between two rows of the same table
            out[-1][1].append(x)
        else:
            out.append((k if k != "blank" else "", [x]))
    final: list[tuple[str, list[Line]]] = []
    for k, rows in out:
        is_table = k and len(rows) >= 2
        if k == "sp" and is_table and not any(_Collector._header(_cells(r.text)) for r in rows[:5]):
            widths = {len(_cells(r.text)) for r in rows}
            is_table = len(widths) == 1 and len(rows) >= 2
        if k in ("|", "tab") and not is_table and len(rows) == 1 and len(_cells(rows[0].text)) >= 3:
            is_table = True
        final.append((k if is_table else "", rows))
    return final


def read_rules(
    mail: Mail,
    *,
    older: bool = False,
    weak: bool = False,
    split: frozenset[int] = frozenset(),
) -> Reading:
    """``older``: also the forwarded or quoted message. ``weak``: weaker quantity signs. ``split``: lines to cut at every product they name."""
    roles = [BODY, ATTACHMENT]
    if older:
        roles.append(FORWARDED)
        if not any(x.role == FORWARDED and x.text.strip() for x in mail.lines):
            roles.append(QUOTED)
    lines = [x for x in mail.lines if x.role in roles]
    if older:  # headers of the forwarded message are not request lines
        lines = [
            x
            for x in lines
            if not re.match(r"^[> *]*(?:da|from|inviato|sent|data|date|a|to|cc|oggetto|subject)\s*:", x.text.strip(), re.I)
            and not re.match(r"^-{3,}", x.text.strip())
        ]
    try:
        sent = date.fromisoformat(mail.date[:10])
    except ValueError:
        sent = date.today()
    c = _Collector(sent, weak, split)
    numbered = _numbered_block(lines)
    for kind, rows in _blocks(lines):
        if kind:
            c.table([(r, _cells(r.text)) for r in rows])
        else:
            for r in rows:
                c.plain(r, r.n in numbered)
    c.flush()
    unique = c.out
    seen: set[tuple[str, str, str | None, str]] = set()
    for q in unique:  # the same line twice may be two machines or a slip: kept, and left to a person
        key = (norm(q.full), q.code, q.qty, q.unit)
        if key in seen:
            q.flags.append("repeated")
        seen.add(key)
    unique = [q for q in unique if q.code or re.search(r"\w", q.full)]  # "x 4" under a list is no line: it is about the list
    for n, q in enumerate(unique, 1):
        q.n = n
    # "2.50" next to "1.000": the same message uses the dot for decimals, so the second may be one
    if _DOT_DECIMAL.search(mail.text(tuple(roles))) or any(
        re.search(r"(?<![\d.,])\d+\.(?:\d{1,2}|0{3,})(?!\d)(?!\.)", q.amount) and not re.search(r"\d\.\d{3}", q.amount)
        for q in unique
    ):
        for q in unique:
            if re.search(r"(?<![\d.,])\d{1,3}\.\d{3}(?!\d)", q.amount):
                q.flags.append("qty_decimal")
    older_lines = {x.n for x in lines if x.role in (FORWARDED, QUOTED)}
    for q in unique:
        if older_lines & set(q.source):
            q.flags.append("older_quote")
    uncertain = [q for q in unique if "qty_weak" in q.flags]
    for q in uncertain:  # the same layout on several lines is a layout, not an accident, unless the number may be a size
        specific = len(A.parse(q.full)) > 1 or bool(_SKUISH.search(q.full))
        if len(uncertain) >= 2 and specific and "qty_table" not in q.flags:
            q.flags.remove("qty_weak")
    body = mail.text((BODY, ATTACHMENT)) or mail.text((FORWARDED, QUOTED))
    reading = Reading(
        classify(mail.subject, body if not older else mail.text(tuple(roles)), len(unique), sum(1 for x in unique if _families(x.full) or _SKUISH.search(x.full))), unique, [], c.delivery, c.delivery_text,
        injections(mail), "older" if older else "weak" if weak else "split" if split else "strict",
    )  # fmt: skip
    reading.headings, reading.table_heads = sorted(c.headings), sorted(c.table_heads)
    reading.unread = [x.as_dict() for x in account(mail, reading, older=older)]
    told = {u["n"] for u in reading.unread if not u["lines"]}
    for w in reading.warnings:
        place = w.partition(":")[0].split()[-1]
        if place.isdigit() and (n := int(place)) not in told:
            reading.unread.append(
                {"n": n, "text": w.partition(":")[2].strip()[:300], "why": "istruzione rivolta a un programma", "lines": []}
            )
    return reading


class RulesReader:
    name = "rules"

    async def read(self, mail: Mail, feedback: list[Feedback]) -> Reading:
        codes = {f["code"] for f in feedback}

        def lines(code: str) -> frozenset[int]:
            return frozenset(n for f in feedback if f["code"] == code for n in f.get("lines", []))

        # in a thread: a long message must not hold up every other visitor, the leases and the health check
        return await asyncio.to_thread(read_rules, mail, older="older" in codes, weak="weak" in codes, split=lines("split"))


def cost(reading: Reading) -> tuple[int, int]:
    """How badly a reading explains the message: words nothing accounts for, words of a line that its own product does not explain,
    lines without a quantity. Between two readings of the same message the smaller one is kept."""
    open_words = sum(len(words(u["why"].partition(":")[2])) or 1 for u in reading.unread)
    odd = sum(len(foreign(x.full)) for x in reading.lines)
    return open_words + odd + sum(
        len({f for f in x.flags if f.startswith("qty_") and f != "qty_approx"}) for x in reading.lines
    ), -len(reading.lines)


@lru_cache(maxsize=5_000)
def foreign(text: str) -> tuple[str, ...]:
    """Words of a request line that say nothing about the product it names: not its name, not one of its attributes, not a word of
    the trade. "catena 10B-2 doppia con 6 giunti": con, 6, giunti."""
    fams = _families(text)
    if not fams:
        return tuple(words(text))
    return tuple(foreign_words(fix_typos(text, LONG), fams))


def check(mail: Mail, reading: Reading, done: frozenset[str] = frozenset()) -> list[Feedback]:
    """What is wrong with a reading, as feedback for another pass. Empty means nothing to ask."""
    out: list[Feedback] = []
    older = [x for x in mail.lines if x.role in (FORWARDED, QUOTED) and x.text.strip()]
    if older and "older" not in done and (not reading.lines or all("qty_missing" in x.flags for x in reading.lines)):
        out.append({"code": "older", "text": "nessuna riga nel testo nuovo: leggere il messaggio inoltrato o citato"})
    asks = bool(_REQUEST.search(norm(mail.subject + " " + mail.text((BODY,)))))
    if not reading.lines and not older and "weak" not in done and asks:
        out.append({"code": "weak", "text": "richiesta senza righe riconosciute: accettare segnali più deboli"})
    lost = {u["n"] for u in reading.unread if u["n"] and (names_product(u["text"]) or A.families(u["text"]))}
    lost |= {n for x in reading.lines if x.flags or foreign(x.full) for n in x.source if not x.row}
    if lost and "split" not in done:
        out.append(
            {
                "code": "split",
                "text": "righe con più di un prodotto o parole che il prodotto non spiega: rileggerle pezzo per pezzo",
                "lines": sorted(lost),
            }
        )
    return out
