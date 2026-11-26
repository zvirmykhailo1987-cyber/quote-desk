# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Whole segments only: a message is accounted for when every segment of it is one of three things.

(a) a row read as a request line, with no word left over;
(b) exactly, case, punctuation and spaces apart, one entry of a closed list of greetings, openings and closings. An entry has no
    free place in it; the only names are the sender's own and his company's, as the address of the mail says them;
(c) a line of the signature: a block that starts right after a closing and has no gap, in which every line is a name, a role, a
    phone number, an address, the sender's own domain or a tax number in its strict form, or a whole known legal notice.

Everything else, whatever its words, is an :class:`Open` part: shown in full to a person, and it holds the lines. There are no words that
are harmless anywhere, because any word is harmful somewhere.
"""

from __future__ import annotations

import hashlib
import itertools
import re
import unicodedata
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any

from quotedesk.catalogue import default_catalogue
from quotedesk.mailparse import ATTACHMENT, BODY, FORWARDED, LEGAL, QUOTED, SIGNATURE, Line, Mail
from quotedesk.textnorm import norm

if TYPE_CHECKING:
    from quotedesk.reader import Reading, RequestLine

TOKEN = re.compile(r"\d+(?:[./]\d+)*|[a-zø]+|[%€$@+=~×°?]")


@dataclass
class Open:
    """A part of the message nothing accounts for."""

    n: int  # mail line, 0 = subject or the whole message
    text: str  # in full: what a person reads before saying that it changes nothing
    why: str
    lines: list[int] = field(default_factory=list)  # request lines it can concern; empty = all
    final: bool = False  # nobody can read it here: the lines stay held
    strict: bool = False  # it may not be confirmed away, whatever it says

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


#: symbols that are only marks: a bullet, a sign that a number or a name may carry
_MARKS = set("+=~|^`´°€$×®™©<>▪■●◦►¨¯¸")
_RULE = re.compile(r"[\s\-–—_=*.~#|·•>:,;!/\+()\[\]\"'▪■●◦►]*")
#: "more than 10", "less than 10", a number with a sign after the bullet
_COMPARED = re.compile(r"(?<![-=])[<>]\s*=?\s*\d|^\s*(?:[-–—*•·]|\d{1,3}[.)])\s+[-–]\s*\d")


def odd(text: str) -> bool:
    """A symbol that may say something ("❌" after a row, "≠", ">10") and that no word of the reading accounts for."""
    t = unicodedata.normalize("NFC", text)
    if any(unicodedata.category(c) in ("So", "Sm", "Sc", "Sk", "Mn", "Me") and c not in _MARKS for c in t):
        return True
    if not re.search(r"[\w?]", t):
        return not _RULE.fullmatch(t)
    return bool(_COMPARED.search(t))


def words(text: str) -> list[str]:
    return TOKEN.findall(norm(text).replace("'", " ").replace("`", " "))


def key_of(text: str) -> str:
    return " ".join(words(text))


def _all(*options: list[str]) -> set[str]:
    keyed = [[key_of(x) for x in o] for o in options]
    return {" ".join(w for w in x if w) for x in itertools.product(*keyed)} - {""}


# the closed list ------------------------------------------------------------------------------------------------------
GREETINGS = {
    key_of(x)
    for x in [
        "buongiorno", "bongiorno", "buon giorno", "buonasera", "buona sera", "buon pomeriggio", "salve", "ciao", "spett.le ditta", "spettabile ditta", "spett. ditta", "gentili signori",
        "egregi signori", "gentile cliente", "gentile fornitore",  "good morning", "dear sirs",
    ]
}  # fmt: skip
_PLEASE = ["", "per favore", "gentilmente", "cortesemente", "per cortesia"]
_GOODS = ["", "per", "di", "per il seguente materiale", "per il materiale seguente", "per i seguenti articoli", "per i seguenti materiali", "per quanto segue", "il seguente materiale", "i seguenti articoli", "i seguenti materiali", "quanto segue",
          "dei seguenti articoli", "del seguente materiale", "di questi articoli", "per questi articoli", "di quanto segue", "di questi materiali"]  # fmt: skip
_PRICE = ["prezzo", "prezzi", "il prezzo", "i prezzi", "un prezzo", "il prezzo e la disponibilita", "prezzo e disponibilita", "prezzi e disponibilita", "preventivo", "un preventivo", "un vostro preventivo", "offerta", "un offerta", "una offerta", "la vostra offerta",
          "la vs offerta", "la vostra migliore offerta", "vostra migliore offerta", "la vs migliore offerta", "migliore offerta", "quotazione", "una quotazione", "la quotazione", "una vostra quotazione", "un offerta di prezzo"]  # fmt: skip
_ASK = ["", "chiedo", "chiediamo", "vi chiedo", "vi chiediamo", "richiedo", "richiediamo", "si richiede", "vorrei", "vorremmo", "avrei bisogno di", "avremmo bisogno di", "ho bisogno di", "abbiamo bisogno di", "ci serve", "ci servono", "mi serve",
        "mi servono", "ci servirebbe", "ci servirebbero", "mi servirebbe", "mi servirebbero", "mi fate", "ci fate", "mi fai", "fatemi", "fateci", "fammi", "mi date", "ci date", "mi dite", "ci dite", "potete farci", "potete farmi", "potreste farci", "potreste farmi",
        "potete inviarci", "potete inviarmi", "potete mandarmi", "potete mandarci", "inviateci", "mandateci", "mi mandate", "ci mandate", "con la presente chiediamo", "con la presente richiediamo", "con la presente vi chiediamo", "con la presente si richiede",
        "con la presente siamo a richiedere", "con la presente siamo a chiedere", "siamo a richiedere", "siamo a chiedere"]  # fmt: skip
OPENINGS = (
    _all(_ASK, _PLEASE, _PRICE, _GOODS)
    | _all(
        ["", "potete", "potreste", "per favore", "gentilmente", "cortesemente", "vogliate"],
        ["quotare", "quotarmi", "quotarci", "mi quotate", "ci quotate", "quotatemi", "quotateci", "quotami", "mi quoti"],
        _PLEASE,
        [*_GOODS[1:], ""],
    )
    | _all(
        ["mi servono", "ci servono", "mi servirebbero", "ci servirebbero", "mi servirebbe", "ci servirebbe", "mi serve", "ci serve", "mi occorrono", "ci occorrono", "avrei bisogno di", "avremmo bisogno di", "ho bisogno di", "abbiamo bisogno di"],
        ["", "questi articoli", "i seguenti articoli", "questi materiali", "i seguenti materiali", "il seguente materiale", "quanto segue"],
    )
    | _all(["prezzi x", "rich prezzo per", "rich prezzi per", "richiesta prezzi per", "richiesta preventivo per", "richiesta offerta per", "preventivo x", "prezzo x"])
    | _all(["mi fate sapere", "ci fate sapere", "fatemi sapere", "fateci sapere", "mi dite", "ci dite"], ["prezzo e disponibilita", "il prezzo", "i prezzi", "prezzi e disponibilita", "prezzo", "prezzi"])
    | _all(["potete", "potreste", "mi fate", "ci fate", "mi potete", "ci potete", "potete farmi", "potete farci"], ["avere", "fare"], _PRICE)
    | _all(["in allegato", "allego", "alleghiamo"], ["la nostra richiesta di offerta", "la richiesta di offerta", "la richiesta", "la lista", "l elenco"])
    | _all(["mi fate", "ci fate"], ["avere"], _PRICE)
    | {key_of(x) for x in ["consegna urgente", "urgente", "si prega di indicare i tempi di consegna", "si prega di indicare prezzo e disponibilita", "indicare i tempi di consegna", "indicare prezzo e tempi di consegna"]}
)  # fmt: skip
CLOSINGS = {
    key_of(x)
    for x in [
        "grazie", "grazie mille", "molte grazie", "tante grazie", "grazie in anticipo", "grazie anticipatamente", "grazie e saluti", "grazie e cordiali saluti", "grazie e buona giornata", "grazie e buon lavoro", "grazie e buona serata", "grazie saluti",
        "grazie per la collaborazione", "grazie della collaborazione", "ringraziando anticipatamente", "ringraziamo anticipatamente", "ringrazio anticipatamente", "saluti", "un saluto", "cordiali saluti", "cordialmente", "cordialita", "distinti saluti",
        "i migliori saluti", "buona giornata", "buon lavoro", "buona serata", "a presto", "ciao", "thx", "best regards", "kind regards", "in attesa di riscontro", "in attesa", "in attesa di un vostro riscontro", "in attesa di vostro riscontro",
        "in attesa di cortese riscontro", "in attesa di riscontro porgiamo cordiali saluti", "in attesa di riscontro porgo cordiali saluti", "in attesa di un cortese riscontro", "porgiamo cordiali saluti", "porgo cordiali saluti", "porgiamo distinti saluti",
        "resto in attesa", "restiamo in attesa", "rimango in attesa", "rimaniamo in attesa", "resto in attesa di riscontro", "restiamo in attesa di riscontro", "restiamo in attesa di vs offerta", "restiamo in attesa di una vostra offerta",
        "resto a disposizione", "restiamo a disposizione", "resto in attesa grazie mille", "resto in attesa grazie",
    ]
}  # fmt: skip
#: closings that end a message: the signature may start after one of these
_GOODS_NAMES = ["", "viteria", "bulloneria", "viteria e varie", "viteria e bulloneria", "minuteria", "cuscinetti", "cinghie", "cuscinetti e supporti", "cinghie e paraoli", "guarnizioni", "utensili", "utensileria", "punte e utensili", "abrasivi", "dpi", "ricambi",
                "materiale", "materiale elettrico", "materiale pneumatico", "materiale idraulico", "valvole", "raccordi", "lubrificanti", "olio e grasso", "ferramenta", "varia", "varie"]  # fmt: skip
SUBJECTS = {"", key_of("(senza oggetto)")} | {key_of(x) for x in _GOODS_NAMES} | _all(
    ["", "richiesta", "richiesta di", "rich", "nuova richiesta"],
    ["preventivo", "offerta", "quotazione", "prezzi", "prezzo", "preventivo materiale", "offerta materiale", "prezzi materiale", "preventivo urgente", "offerta urgente", "prezzi urgente", "rdo", "offerta prezzi"],
    _GOODS_NAMES,
) | {key_of(x) for x in ["richiesta", "rdo", "r d o", "urgente", "richiesta urgente"]}  # fmt: skip
HEADERS = {
    key_of(x)
    for x in [
        "pos", "pos.", "posizione", "riga", "n", "nr", "codice", "cod", "cod.art", "cod. art.", "codice articolo", "vs codice", "ns codice", "cod. fornitore", "codice fornitore", "articolo", "descrizione", "descr", "descrizione articolo", "materiale", "prodotto",
        "q.ta", "qta", "q.tà", "quantita", "quantità", "q", "um", "u.m.", "unita", "unità", "unità di misura", "pz", "pezzi", "misura",
    ]
}  # fmt: skip
ROLES = {
    key_of(x)
    for x in [
        "ufficio acquisti", "uff acquisti", "uff. acquisti", "responsabile acquisti", "resp. acquisti", "acquisti", "ufficio tecnico", "ufficio commerciale", "ufficio approvvigionamenti", "approvvigionamenti", "manutenzione", "ufficio manutenzione",
        "uff. manutenzione", "responsabile manutenzione", "resp. manutenzione", "magazzino", "responsabile magazzino", "responsabile produzione", "produzione", "officina", "capo officina", "titolare", "direzione", "amministrazione", "buyer", "purchasing",
        "purchasing office", "purchasing department", "purchasing manager",
    ]
}  # fmt: skip
LEGAL_FORMS = {
    "srl",
    "s r l",
    "spa",
    "s p a",
    "snc",
    "s n c",
    "sas",
    "s a s",
    "srls",
    "doo",
    "d o o",
    "gmbh",
    "ltd",
    "scarl",
    "soc coop",
    "coop",
    "",
}
TITLES = {"", "ing", "geom", "dott", "dott ssa", "rag", "sig", "sig ra", "arch", "p i"}
#: whole notices, word for word
NOTICES = {
    key_of(x)
    for x in [
        "Le informazioni contenute in questo messaggio sono riservate ai sensi del Regolamento UE 2016/679. Se non siete il destinatario, vi preghiamo di cancellarlo.",
        "Prima di stampare questa e-mail pensa all'ambiente.",
        "Prima di stampare, pensa all'ambiente.",
        "Le informazioni contenute in questo messaggio sono riservate e destinate esclusivamente al destinatario. Se avete ricevuto questo messaggio per errore, vi preghiamo di cancellarlo e di avvisare il mittente.",
        "Questo messaggio è riservato ed è destinato esclusivamente al destinatario. Se lo avete ricevuto per errore, vi preghiamo di eliminarlo e di avvisare il mittente.",
        "Le informazioni contenute nella presente comunicazione e i relativi allegati possono essere riservate e sono, comunque, destinate esclusivamente alle persone o alla Società sopraindicati.",
        "This e-mail and any attachments are confidential and intended solely for the addressee.",
        "Inviato da iPhone", "Inviato dal mio iPhone", "Inviato dal mio telefono", "Inviato da Outlook per Android", "Inviato da Outlook per iOS", "Sent from my iPhone",
    ]
}  # fmt: skip
PROVINCES = set(["ag", "al", "an", "ao", "ap", "aq", "ar", "at", "av", "ba", "bg", "bi", "bl", "bn", "bo", "br", "bs", "bt", "bz", "ca", "cb", "ce", "ch", "cl", "cn", "co", "cr", "cs", "ct", "cz", "en", "fc", "fe", "fg", "fi", "fm", "fr", "ge", "go", "gr", "im", "is", "kr", "lc", "le", "li", "lo", "lt", "lu", "mb", "mc", "me", "mi", "mn", "mo", "ms", "mt", "na", "no", "nu", "or", "pa", "pc", "pd", "pe", "pg", "pi", "pn", "po", "pr", "pt", "pu", "pv", "pz", "ra", "rc", "re", "rg", "ri", "rm", "rn", "ro", "sa", "si", "so", "sp", "sr", "ss", "su", "sv", "ta", "te", "tn", "to", "tp", "tr", "ts", "tv", "ud", "va", "vb", "vc", "ve", "vi", "vr", "vt", "vv"])  # fmt: skip
FIRST_NAMES = set(
    """adriano agnese alberto aldo alessandra alessandro alessia alessio alfredo alice ambra andrea angela angelo anna annalisa antonella antonio arianna
    armando arturo barbara beatrice benedetta bruno carla carlo carolina caterina cecilia chiara cinzia claudia claudio corrado cristian cristiana
    cristiano cristina damiano daniela daniele dario davide debora denis diana diego domenico donatella edoardo elena eleonora elisa elisabetta emanuela
    emanuele emilio enrico enzo erica ermanno ernesto eugenio fabiana fabio fabrizia fabrizio federica federico ferdinando filippo fiorenzo flavio franca
    francesca francesco franco gabriele gabriella gaia geri giacomo gianfranco gianluca gianni giada giancarlo gianmarco gino giorgia giorgio giovanna
    giovanni giulia giuliana giuliano giulio giuseppe giuseppina grazia graziano guido ilaria irene ivan ivana ivano ivo jacopo laura lara leonardo
    letizia lia lidia linda lino lisa livio lorella loredana lorena lorenza lorenzo loris luca lucia luciana luciano ludovica luigi luisa manuel manuela
    mara marcella marcello marco margherita maria mariangela mario marina mariella marta martina massimiliano massimo matilde matteo mattia maura maurizio
    mauro michela michele milena mirco mirko monica morena moreno nadia nicola nicolo nicoletta nino noemi olga omar oreste oscar ottavio paola paolo
    pasquale patrizia patrizio piera piero pietro pino raffaele raffaella renata renato renzo riccardo rita roberta roberto rocco romano rosa rosanna
    rossella ruggero sabrina salvatore samuele sandra sandro sara serena sergio silvana silvano silvia simona simone sofia sonia stefania stefano susanna
    tamara tania tatiana teresa tiziana tiziano tommaso ugo umberto valentina valentino valeria valerio vanessa vera veronica vincenzo vito vittoria
    vittorio viviana walter""".split()  # noqa: SIM905
)
#: separators between the segments of a line; not inside numbers, sizes, codes or abbreviations
_BREAK = re.compile(r"(?<!\d)[,;:!](?!\d)|[,;:!](?=\s|$)|\.(?=\s|$)|\?+|\s[-–—|/·•*]\s|\||\t|\(|\)|[\"«»“”]")
_CONNECTORS = {"e", "ed", "poi", "piu"}


@dataclass(frozen=True)
class Who:
    """What the address of the mail says about its sender: the only free text a closing or a signature may hold."""

    names: frozenset[str]
    firms: frozenset[str]
    address: str
    domain: str


def who(mail: Mail) -> Who:
    local, _, domain = mail.sender.lower().partition("@")
    parts, known = words(mail.sender_name), set(re.findall(r"[a-z]{2,}", local)) | FIRST_NAMES
    # the display name is free text of the sender: it is a name only beside a first name or the address, and never an instruction
    if len(parts) > 3 or not set(parts) & known or _CHANGE.search(" ".join(parts)):
        parts = [x for x in re.findall(r"[a-z]{2,}", local) if not _CHANGE.search(x)]
    names = {" ".join(parts), " ".join(reversed(parts))} | set(parts)
    if len(parts) == 2:
        a, b = parts
        names |= {f"{a[0]} {b}", f"{b[0]} {a}", f"{a[0]} {b[0]}"}
    firm = " ".join(re.findall(r"[a-z0-9]+", domain.rpartition(".")[0]))
    firms = {firm.replace(" ", "")} if len(firm) > 3 and domain.count(".") == 1 else set()
    customer = default_catalogue().by_domain.get(domain)  # the name we have on file for this address
    if customer is not None:
        firms.add(_bare_firm(key_of(customer.name)))
    return Who(frozenset(n for n in names if len(n) > 1), frozenset(firms), mail.sender.lower(), domain)


def _is_firm(key: str, me: Who) -> bool:
    """The company of the address, with or without its legal form, however it is spaced: "Torneria Monte Grappa S.r.l."."""
    return bool(key) and _bare_firm(key) in me.firms


def _bare_firm(key: str) -> str:
    tail = next((f for f in sorted(LEGAL_FORMS, key=len, reverse=True) if f and key.endswith(" " + f)), "")
    return key.removesuffix(tail).replace(" ", "")


def _is_closed(piece: str) -> bool:
    """One entry, or a greeting followed by one entry."""
    k = key_of(piece)
    if k in GREETINGS or k in OPENINGS or k in CLOSINGS:
        return True
    return any(k.startswith(g + " ") and k[len(g) + 1 :] in OPENINGS for g in GREETINGS)


def segments(text: str) -> list[str]:
    return [p for p in _BREAK.split(text) if words(p)]


def closed_line(text: str, me: Who) -> str:
    """'' if it is not made of entries of the list; 'closing' if it ends the message, else 'entry'."""
    if re.search(r"\?{2,}|\(\s*\?|^\W*\?", text):
        return ""
    pieces = [text] if _is_closed(text) else segments(text)
    last = ""
    for k, p in enumerate(pieces):
        key = key_of(p)
        if _is_closed(p):
            last = "closing" if key in CLOSINGS and (key != "ciao" or (k and k + 1 == len(pieces))) else "entry"
        elif last == "closing" and (key in me.names or _is_firm(key, me)):
            continue  # "Grazie, Chiara"
        else:
            return ""
    return last


_PHONE = re.compile(
    r"(?:(?:tel|telefono|cell|cellulare|mob|mobile|fax|t|m|c|ph)\.? ?:? ?)?(?:(?:\+|00)39[ .]?)?(?:0\d{1,3}|3\d{2})(?:[ ./-]?\d{2,8}){1,3}",
    re.I,
)
_VAT = re.compile(
    r"(?:p\.? ?iva|partita iva|c\.? ?f\.?(?: e p\.? ?iva)?|p\.? ?iva e c\.? ?f\.?|codice fiscale)[ .:]*(?:it ?)?\d{11}", re.I
)
_TOWN = r"\d{5} [A-ZÀ-Ý][a-zà-ÿ']+(?: [A-Za-zÀ-ÿ']+){0,3} \(?(?P<pr>[A-Z]{2})\)?"
_STREET = re.compile(
    rf"(?:via|viale|v\.le|piazza|p\.zza|corso|c\.so|strada|largo|vicolo|localit[aà]|loc\.)(?: [A-ZÀ-Ý][\w.'’à-ÿ]*| (?:del|della|dei|delle|di|da|degli))+,? \d{{1,4}}(?:/\w)?,? ?[-–]? ?{_TOWN}",
    re.I,
)  # fmt: skip


def _contact(piece: str, me: Who) -> bool:
    t = piece.strip(" .,;*_")
    k = key_of(t)
    if not k:
        return True
    if any(k == f"{title} {n}".strip() for title in TITLES for n in me.names) or _is_firm(k, me) or k in ROLES:
        return True
    if any(k.startswith(r + " ") and _is_firm(k[len(r) + 1 :], me) for r in ROLES):
        return True
    if _PHONE.fullmatch(t):
        return 8 <= len(re.sub(r"\D", "", re.sub(r"(?:\+|\b00)39", "", t))) <= 12
    if _VAT.fullmatch(t):
        return True
    low = re.sub(r"^(?:e-?mail|mail|pec|web|sito)[ .:]*", "", t.lower())
    return bool(me.domain) and (
        low == me.address or low in (me.domain, f"www.{me.domain}", f"https://www.{me.domain}", f"http://www.{me.domain}")
    )


def contact_line(text: str, me: Who) -> bool:
    t = text.strip()
    for rx in (_STREET, re.compile(_TOWN)):
        if m := rx.fullmatch(t.strip(" .,-")):
            return m["pr"].lower() in PROVINCES
    return all(_contact(p, me) for p in re.split(r"\s[-–—|·•/]\s|\||,\s|\t", t))


def unaccounted(mail: Mail, ours: frozenset[str] = frozenset()) -> list[Line]:
    """Lines of the new text (body, signature, footer) that are neither entries of the list nor part of the signature block.
    ``ours``: lines we wrote ourselves, which an answer may quote back."""
    me = who(mail)
    lines = [x for x in mail.lines if x.role in (BODY, SIGNATURE, LEGAL) and (re.search(r"[\w?]", x.text) or odd(x.text))]
    out: list[Line] = []
    block = False
    skip = 0
    for i, x in enumerate(lines):
        if skip:
            skip -= 1
            continue
        text = x.text.strip()
        if odd(text):
            block = False
            out.append(x)
            continue
        n = next((j for j in range(1, 7) if key_of(" ".join(y.text for y in lines[i : i + j])) in NOTICES), 0)
        if block and n:
            skip = n - 1
            continue
        kind = closed_line(text, me)
        if kind:
            block = block or kind == "closing"
            continue
        if block and contact_line(text, me):
            continue
        block = False
        if key_of(text) in ours:
            continue
        out.append(x)
    return out


def _leftover(text: str, taken: Counter[str], me: Who) -> list[str]:
    """Runs of words of a line that its requests did not use, whole; a connector between two requests is not one."""
    flat: list[tuple[str, str]] = []  # (token, "used" | "free" | "break")
    for part in re.split(f"({_BREAK.pattern})", text):
        if not part:
            continue
        toks = words(part)
        if _BREAK.fullmatch(part) and not [t for t in toks if t != "?"]:
            flat.append(("", "break"))
            continue
        for t in toks:
            if taken[t] > 0:
                taken[t] -= 1
                flat.append((t, "used"))
            else:
                flat.append((t, "free"))
    runs: list[str] = []
    k = 0
    while k < len(flat):
        if flat[k][1] != "free":
            k += 1
            continue
        j = k
        while j < len(flat) and flat[j][1] == "free":
            j += 1
        run = " ".join(t for t, _ in flat[k:j])
        before = any(s == "used" for _, s in flat[:k])
        after = any(s == "used" for _, s in flat[j:])
        if not (
            (run in _CONNECTORS and before and after)
            or _is_closed(run)
            or (run in me.names and flat[k - 1][1] == "break" and not after)
        ):
            runs.append(run)
        k = j
    if re.search(r"\?{2,}|\(\s*\?\s*\)|^\W*\?\W*$", text) or (
        re.match(r"\s*(?:[-*•·–—]|\d{1,3}[.)])\s", text) and text.rstrip().endswith("?")
    ):
        runs.append("?")
    return runs


def _table_head(text: str) -> bool:
    cells = [c for c in re.split(r"[|;\t]|\s{2,}", text) if words(c)]
    return bool(cells) and all(key_of(c) in HEADERS for c in cells)


def account(mail: Mail, reading: Reading, *, older: bool) -> list[Open]:
    me = who(mail)
    out: list[Open] = []
    by_line: dict[int, list[RequestLine]] = {}
    for q in reading.lines:
        for n in q.source:
            by_line.setdefault(n, []).append(q)
    subject = re.sub(r"^(?:(?:re|r|i|fw|fwd|aw)\s*:\s*)+", "", mail.subject.strip(), flags=re.I)
    if odd(subject) or not (key_of(subject) in SUBJECTS or all(key_of(p) in SUBJECTS for p in segments(subject))):
        out.append(Open(0, f"oggetto: {mail.subject.strip()}", "oggetto non compreso"))
    free = {x.n for x in unaccounted(mail)}
    headings = Counter(key_of(q.heading) for q in reading.lines if q.heading)
    for x in mail.lines:
        text = x.text.strip()
        own = by_line.get(x.n, [])
        if x.role in (FORWARDED, QUOTED):
            continue
        if odd(x.text):  # whatever the row says, a symbol in it may say the opposite
            out.append(Open(x.n, text, "simbolo non compreso", strict=True))
            continue
        if not re.search(r"[\w?]", text):
            continue
        if x.role == ATTACHMENT and re.fullmatch(
            r"\[allegato: (?:richiesta|rdo|offerta|preventivo|lista|elenco|materiale|testo|allegato)\.?\w{0,4}\]", text, re.I
        ):
            continue
        if x.n not in free and x.role != ATTACHMENT and not own:
            continue
        if x.n in reading.table_heads and _table_head(text):
            continue
        taken: Counter[str] = Counter()
        for q in own:
            taken.update(words(q.used))
        if x.n in reading.headings and not own:
            head = next((h for h in headings if h and (Counter(h.split()) - Counter(words(text))) == Counter()), "")
            taken.update(head.split())
        left = _leftover(x.text, taken, me)
        if left:
            out.append(Open(x.n, text, f"non compreso: {' / '.join(left)}"))
    history = [x.text.rstrip() for x in mail.lines if x.role in (FORWARDED, QUOTED) and x.text.strip()]
    if history:
        why = (
            "messaggio precedente: le sue righe si propongono, non si accettano"
            if older
            else "messaggio precedente citato o inoltrato, non letto"
        )
        out.append(Open(0, "\n".join(history), why, strict=True))
    for name in mail.unread:
        out.append(Open(0, f"allegato {name}", "formato non letto: aprirlo fuori da qui", final=True))
    for note in mail.notes:
        out.append(Open(0, note, "da controllare", strict=True))
    if mail.truncated:
        out.append(Open(0, "messaggio tagliato", "oltre il limite di lunghezza: il resto non è stato conservato", final=True))
    return out


# what a person may confirm --------------------------------------------------------------------------------------------
#: a number, a negation, a change or a cancellation: such a part may be put into lines or asked about, never waved through
_CHANGE = re.compile(
    r"[\d½¼]|\b(?:non|no|nessun\w*|niente|nulla|mai|senza|nemmeno|neanche|tranne|eccetto|salvo|escl\w*|meno|piu|oltre|solo|soltanto|unicamente|invece|anzi|pero|via|basta|stop|ferm[aio]\w*|aspett\w*|annull\w*|cancell\w*|sospen\w*|"
    r"elimin\w*|togli\w*|rinunc\w*|rimand\w*|revoc\w*|disd\w*|dimentic\w*|ignor\w*|lasci\w*|superat\w*|raddopp\w*|doppi\w*|tripl\w*|quadrupl\w*|quintupl\w*|moltiplic\w*|dimezz\w*|meta|multipl\w*|volt[ae]|copi[ae]|"
    r"corregg\w*|correz\w*|rettific\w*|sbagli\w*|errat\w*|error\w*|cambi\w*|modific\w*|sostitu\w*|variaz\w*|variat\w*|aggiung\w*|ogni|ognun\w*|ciascun\w*|cadaun\w*|singol\w*|entramb\w*|altrettant\w*|stess\w*|medesim\w*|"
    r"idem|uguale|uguali|anche|pure|quantit\w*|total\w*|tutt\w*|migliai\w*|centinai\w*|dozzin\w*|paia|paio|due|tre|quattro|cinque|sei|sette|otto|nove|dieci|dodici|venti|trenta|cinquanta|cento|mille|duecento|cinquecento|"
    r"ultim[ao]|seconda|terza|abbiamo|arrivat\w*|trovat\w*|inox|zinc\w*|brunit\w*|ottone|filett\w*)\b|\?"
)  # fmt: skip


def part_id(u: dict[str, Any]) -> str:
    return hashlib.sha256(repr((u["n"], u["text"], u["why"], sorted(u.get("lines") or []))).encode()).hexdigest()[:16]


def confirmable(u: dict[str, Any]) -> bool:
    return not u.get("final") and not u.get("strict") and not _CHANGE.search(norm(u["text"].removeprefix("oggetto: ")))
