# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The words that go to the customer: the quote e-mail and the questions. Templates and data, no model."""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from quotedesk import attrs as A
from quotedesk import matching as M
from quotedesk.account import FIRST_NAMES, words
from quotedesk.catalogue import Catalogue
from quotedesk.pricing import fmt_eur, fmt_qty
from quotedesk.textnorm import norm

COMPANY = {
    "name": "Forniture Industriali Esempio S.r.l.",
    "address": "Via dell'Industria 1, 35100 Padova (PD)",
    "vat": "P.IVA 00000000000",
    "email": "preventivi@forniture-esempio.example",
    "note": "Azienda inventata: ogni dato è dimostrativo.",
}
MONTHS = (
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
)


def it_date(iso: str) -> str:
    d = date.fromisoformat(iso[:10])
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def short_date(iso: str) -> str:
    d = date.fromisoformat(iso[:10])
    return f"{d.day:02d}/{d.month:02d}/{d.year}"


UNIT_IT = {"PZ": "pz", "M": "m", "KG": "kg", "L": "l", "PA": "paia", "CF": "conf.", "ROT": "rotoli", "SET": "serie", "": ""}


QUALE = {
    "family": "quale articolo", "thread": "quale filetto", "length": "quale lunghezza", "norm": "quale norma", "mat": "quale materiale o finitura", "cls": "quale classe di resistenza", "diam": "quale diametro",
    "dims": "quali misure", "bearing": "quale sigla", "seal": "con quali schermi", "play": "con quale gioco", "profile": "quale profilo e quale lunghezza", "chain": "semplice o doppia", "kind": "quale tipo", "tube": "per quale diametro del tubo",
    "gas": "quale filetto", "color": "quale colore", "hose": "quale tipo di tubo", "dn": "quale DN", "conn": "con quali attacchi", "range": "quale campo di serraggio", "disc": "quale diametro", "thick": "quale spessore",
    "use": "per quale materiale", "grit": "quale grana", "size": "quale taglia o formato", "valve": "con o senza valvola", "cores": "quanti conduttori", "section": "quale sezione", "poles": "quanti poli", "amp": "quale corrente",
    "letter": "quale curva", "vg": "quale viscosità", "liters": "in quale confezione, in litri", "ml": "in quale confezione, in ml",
}  # fmt: skip


ASK_QTY = {
    "older_quote": "è in un messaggio precedente, va inclusa nell'offerta? E in quale quantità?",
    "qty_conflict": "la riga riporta due quantità diverse, quale vale?",
    "qty_multiple": "chiede più quantità, per quale preferisce l'offerta?",
    "qty_approx": "la quantità è indicativa, per quanti pezzi prepariamo l'offerta?",
    "repeated": "compare due volte, le quantità vanno sommate?",
    "qty_missing": "quale quantità?",
}


def question_for(row: dict[str, Any], catalogue: Catalogue) -> str:
    """One precise question for one open line, or '' when only our own staff can settle it."""
    what = row["full"] or row["code"] or row["quote"]
    if row["status"] == M.AMBIGUOUS and row["missing"]:
        key = row["missing"][0]
        options = [label for label, _ in _offered(row, catalogue)]
        asked = A.ATTR_IT.get(key, key)
        tail = f" ({', '.join(options)})" if 1 < len(options) <= 5 else ""
        q = f"«{what}»: {QUALE.get(key, 'quale ' + asked)}{tail}?"
        return q + (" E quale quantità?" if row["qty_why"] else "")
    if row["status"] == M.REPLACED and row["candidates"]:
        new = next((c for c in row["candidates"] if (i := catalogue.by_sku.get(c["sku"])) and i.active), None)
        if new:
            return f"«{what}» è fuori produzione. Va bene in sostituzione {new['desc']}?"
    if row["status"] == M.CONFLICT:
        return f"«{what}»: il codice e la descrizione non concordano. Può confermarci quale dei due vale?"
    if row["status"] == M.NOT_FOUND:
        return f"«{what}»: non troviamo l'articolo. Può indicarci il codice o le misure complete?"
    if row["status"] == M.CONFIRM and row["candidates"]:
        return f"«{what}»: intende {row['candidates'][0]['desc']}?"
    if row["status"] == M.OK and row["qty_why"]:
        said = next((ASK_QTY[f] for f in row.get("flags") or [] if f in ASK_QTY), "")
        if not said and row["qty_why"].endswith("?"):
            said = row["qty_why"]
        return f"«{what}»: {said or 'può confermarci la quantità?'}"
    return ""


def _offered(row: dict[str, Any], catalogue: Catalogue) -> list[tuple[str, Any]]:
    """(what the question offers, an item that has it), each once."""
    key = row["missing"][0]
    out: dict[str, Any] = {}
    for c in sorted(row["candidates"], key=lambda c: c["sku"]):
        item = catalogue.by_sku.get(c["sku"])
        if item is None:
            continue
        value = A.FAMILY_IT.get(item.family, item.family) if key == "family" else _option(item.attrs, key)
        if value:
            out.setdefault(value, item)
    return list(out.items())


def options_of(row: dict[str, Any], catalogue: Catalogue) -> dict[str, str]:
    """For each choice we offered, the words that add exactly that to the request ("20" -> "20 litri"): what they add is read back."""
    if row["status"] != M.AMBIGUOUS or not row["missing"]:
        return {}
    key, full = row["missing"][0], row["full"]
    out: dict[str, str] = {}
    for label, item in _offered(row, catalogue):
        value = item.attrs.get(key, "")
        for phrase in (label, f"DIN {value}", f"{value} litri", f"ø{value}", f"spessore {value}", f"{value} mm", f"x{value}"):
            text = f"{full} {phrase}"
            fams = A.families(text)
            if item.family not in fams:
                continue
            if key == "family":
                fits = set(fams) < set(A.families(full))
            else:
                read = A.parse(text)
                fits = value in read.get(key, ()) and len(read[key]) == 1
            if fits and not A.compare(A.parse(text), item.attrs)[0]:
                out[norm(label)] = phrase
                break
    return out


def _option(attrs: dict[str, str], key: str) -> str:
    value = attrs.get(key, "")
    if key == "norm":
        return f"DIN {value}" if value not in ("7380",) else f"ISO {value}"
    if key == "mat" and attrs.get("cls"):
        return f"{value} cl. {attrs['cls']}"
    return value


_NAME = re.compile(r"[^\W\d_]+(?:['’. -]+[^\W\d_]+){0,3}\.?")


def _greeting(catalogue: Catalogue, state: dict[str, Any]) -> str:
    """The sender's name only if it is nothing but a name: our own mail must not repeat a sentence somebody put there."""
    c = catalogue.customers.get(state.get("customer_id") or "")
    name = str(state["mail"].get("sender_name") or (c.contact if c else "")).strip()
    parts = re.findall(r"[^\W\d_]+", name)
    fine = bool(_NAME.fullmatch(name)) and len(name) <= 40 and all(p[:1].isupper() for p in parts)
    known = {norm(p) for p in parts} <= FIRST_NAMES | set(words(c.contact if c else "")) | set(
        re.findall(r"[a-z]+", norm(state["mail"].get("sender", "")))
    )
    return (
        f"Gentile {name},"
        if fine
        and (known or (len(parts) == 2 and norm(parts[0]) in FIRST_NAMES) or (norm(parts[-1]) in FIRST_NAMES and len(parts) == 2))
        else "Buongiorno,"
    )


def quote_mail(state: dict[str, Any], catalogue: Catalogue) -> tuple[str, str]:
    q = state["quote"]
    t = q["totals"]
    rows = []
    for x in q["lines"]:
        rows.append(f"- {x['sku']}  {x['desc']}: {fmt_qty(x['qty'])} {UNIT_IT[x['unit']]}, {fmt_eur(x['total'])}")
    body = [
        _greeting(catalogue, state),
        "",
        "grazie per la richiesta. Di seguito la nostra offerta; il documento completo è allegato.",
        "",
        *rows,
        "",
        f"Merce: {fmt_eur(t['goods'])}",
    ]
    if t["handling"] != "0.00":
        body.append(f"Contributo di gestione: {fmt_eur(t['handling'])}")
    body.append("Trasporto: porto franco" if t["transport"] == "0.00" else f"Trasporto: {fmt_eur(t['transport'])}")
    body += [
        f"Imponibile: {fmt_eur(t['taxable'])}",
        f"{t['vat_text']}: {fmt_eur(t['vat'])}",
        f"Totale: {fmt_eur(t['total'])}",
        "",
        f"Offerta valida fino al {it_date(t['valid_until'])}.",
    ]
    late = max((x["ships"] for x in q["lines"]), default="")
    if late:
        body.append(f"Spedizione prevista entro il {it_date(late)}, salvo il venduto.")
    declined = [
        state["matches"][str(n)]["full"]
        for n in q["excluded"]
        if ((state.get("overrides") or {}).get(str(n)) or {}).get("declare")
    ]
    if declined:
        body.append(f"Non possiamo offrire: {'; '.join(declined)}.")
    changed = [n for x in q["lines"] for n in x["notes"] if n.startswith("quantità portata")]
    if changed:
        body.append("Alcune quantità sono state adeguate alla confezione: sono indicate nel documento.")
    body += ["", "Restiamo a disposizione.", "Cordiali saluti", COMPANY["name"]]
    return f"Offerta per la vostra richiesta del {it_date(state['mail'].get('date') or state['today'])}", "\n".join(body)


def question_mail(state: dict[str, Any], catalogue: Catalogue) -> tuple[str, str]:
    qs = state["quote"]["questions"]
    lines = [f"{i}. {q['text']}" for i, q in enumerate(qs, 1)]
    body = [
        _greeting(catalogue, state),
        "",
        "grazie per la richiesta. Per prepararle un'offerta precisa ci serve un chiarimento:"
        if len(qs) == 1
        else "grazie per la richiesta. Per prepararle un'offerta precisa ci servono alcuni chiarimenti:",
        "",
        *lines,
        "",
        "Può rispondere a questo messaggio" + (", indicando il numero della domanda." if len(qs) > 1 else "."),
        "Cordiali saluti",
        COMPANY["name"],
    ]
    return f"Chiarimento sulla vostra richiesta del {it_date(state['mail'].get('date') or state['today'])}", "\n".join(body)
