# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The LangGraph: a main graph and two sub-graphs.

    ingresso ─► lettore ─► prezzatore ─► bozza ─► approvazione (interrupt) ─► invio ─► (changed meanwhile) correggi
                                          │  │  └► domanda ─► attesa_cliente (interrupt) ─► risposta_cliente ─► prezzatore
                                          │  └► correggi ─► prezzatore
                                          └► chiudi

* ``lettore``: leggi_regole ⇄ conta. ``conta`` is the verifier: it subtracts what was read from the message, keeps the reading
  that leaves less unexplained, and asks for another reading of exactly the lines that are not explained. Then leggi_modello ►
  verifica_citazioni where something is still open and a model is configured.
* ``prezzatore``: cerca ► contraddizioni ► calcola ► verifica_totali. ``contraddizioni`` knows the catalogue: words of a
  line that no product explains become an open part of the message and hold the other lines too; a line that may be about another
  line ("Viti: 5000" under "500 viti TE M8x35") holds that one.

evals/ablation.py measures what each of these edges changes (an edge from the pricer back to the reader changed nothing on any
set and was removed). State is plain JSON with a version (runtime.STATE_VERSION), so a
checkpoint written by one process is readable by any other, also after an upgrade.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, TypedDict

import psycopg
from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy, interrupt

from quotedesk import attrs as A
from quotedesk import drafting, pricing
from quotedesk import matching as M
from quotedesk import memory as mem
from quotedesk import quantity as Q
from quotedesk.account import confirmable, part_id
from quotedesk.answer import read_answer
from quotedesk.catalogue import Catalogue, Customer, Item
from quotedesk.db import digest
from quotedesk.llm import LLMUnavailable, ModelReader, merge, verify
from quotedesk.mailparse import Mail, parse
from quotedesk.matching import Match, Matcher
from quotedesk.reader import OTHER, REQUEST, UNSURE, Feedback, LineReader, Reading, RequestLine, RulesReader, check, cost, foreign
from quotedesk.runtime import Ctx, Limits, Tracer, node

MODE_IT = {"strict": "solo il testo nuovo", "older": "anche il messaggio precedente", "weak": "accettati segnali più deboli"}
MAX_READS = 4  # passes of the reader per request of the main graph


class QuoteState(TypedDict, total=False):
    v: int
    run_id: str
    workspace: str
    today: str
    mail: dict[str, Any]
    customer_id: str | None
    customer_assigned: bool
    confirmed: list[str]  # open parts a person has read, one by one, and found harmless
    kind_ok: bool  # a person said that the message does ask for a price
    force: bool  # a person reopened a message the classifier had closed
    reading: dict[str, Any]
    model_answer: dict[str, Any]
    feedback: list[Feedback]
    passes: int  # reader passes in this visit
    reread: bool
    best: dict[str, Any]  # the reading that explains most so far
    matches: dict[str, Any]  # line number -> match
    overrides: dict[str, Any]  # line number -> what a person decided
    quote: dict[str, Any]
    decision: dict[str, Any]
    outcome: str
    question: dict[str, Any]
    replies: list[str]  # short memory: what the customer answered on this thread
    revisions: int
    spent: dict[str, Any]
    result: dict[str, Any]


Store = Callable[..., Awaitable[Any]]


@dataclass
class Deps:
    """Everything a node may need, injected: the database side is three small callables, fakes in tests."""

    catalogue: Catalogue
    matcher: Matcher
    tracer: Tracer
    limits: Limits = field(default_factory=Limits)
    reader: LineReader = field(default_factory=RulesReader)
    model: ModelReader | None = None
    today: Callable[[], date] | None = None  # the calendar: a run may wait for weeks, and prices and dates must not
    edges: frozenset[str] = frozenset({"reader_cycle", "pricer_to_message"})  # ablation switches them off
    find_sent: Store | None = None  # (run_id, kind, key) -> what was already sent, or None
    load_rules: Store | None = None  # (workspace, customer_id) -> list[Rule], approved only
    propose_rule: Store | None = None  # (workspace, customer_id, proposal, run_id, actor, evidence) -> None
    write_outbox: Store | None = None  # (state, kind, recipient, subject, body, quote, key) -> dict


def _customer(d: Deps, state: dict[str, Any]) -> Customer | None:
    return d.catalogue.customers.get(state.get("customer_id") or "")


# reader sub-graph -----------------------------------------------------------------------------------------------------
def reader_graph(d: Deps) -> Any:
    async def leggi_regole(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        mail = Mail.from_dict(state["mail"])
        feedback = state.get("feedback") or []
        reading = await d.reader.read(mail, feedback)
        ctx.notes.append(f"{len(reading.lines)} righe, {MODE_IT.get(reading.mode, reading.mode)}")
        return {"reading": reading.as_dict(), "passes": int(state.get("passes") or 0) + 1}

    async def conta(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        """The verifier: what this reading leaves unexplained, against the best one so far."""
        mail = Mail.from_dict(state["mail"])
        new = Reading.from_dict(state["reading"])
        best = Reading.from_dict(state["best"]) if state.get("best") else None
        if best is not None and best.lines and cost(new) >= cost(best):
            ctx.notes.append("la rilettura non spiega di più: resta la precedente")
            new = best
        ctx.notes.append(
            f"{len(new.unread)} parti non comprese, {sum(len(foreign(x.full)) for x in new.lines)} parole non spiegate nelle righe"
        )
        tried = list(state.get("feedback") or [])
        found = check(mail, new, frozenset(f["code"] for f in tried)) if "reader_cycle" in d.edges else []
        for f in found:
            ctx.notes.append(str(f["text"]))
        return {"reading": new.as_dict(), "best": new.as_dict(), "feedback": [*tried, *found], "reread": bool(found)}

    async def leggi_modello(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        assert d.model is not None
        ctx.allow("model.read")
        reading = Reading.from_dict(state["reading"])
        unsure = [{"code": "unsure", "text": f"riga {u['n']}: {u['why']}"} for u in reading.unread] + [
            {"code": "unsure", "text": f"riga {x.source[0]}: {', '.join(x.flags)}"} for x in reading.lines if _unsure(x)
        ]
        try:
            from quotedesk.llm import prompt_of

            answer = await d.model.ask(prompt_of(Mail.from_dict(state["mail"]), unsure))
        except LLMUnavailable as exc:  # fallback: the rules' reading stands, and the page says why
            ctx.notes.append(f"modello non disponibile: {exc}")
            return {"model_answer": {}}
        u = d.model.usage
        ctx.charge(int(u.get("tokens_in", 0)), int(u.get("tokens_out", 0)), u.get("cost_usd", "0"))
        return {"model_answer": answer}

    async def verifica_citazioni(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        answer = state.get("model_answer") or {}
        if not answer:
            return {}
        lines, rejected = verify(Mail.from_dict(state["mail"]), answer)
        ctx.notes.append(f"{len(lines)} righe con citazione verificata, {len(rejected)} scartate")
        merged = merge(Reading.from_dict(state["reading"]), Reading(REQUEST, lines, rejected, mode="model"))
        return {"reading": merged.as_dict(), "best": merged.as_dict()}

    def after_check(state: dict[str, Any]) -> Literal["leggi_regole", "leggi_modello", "__end__"]:
        if state.get("reread") and int(state.get("passes") or 0) < MAX_READS:
            return "leggi_regole"
        reading = Reading.from_dict(state["reading"])
        if (
            d.model is not None
            and reading.kind in (REQUEST, UNSURE)
            and not state.get("model_answer")
            and (any(u["n"] for u in reading.unread) or any(_unsure(x) for x in reading.lines))
        ):
            return "leggi_modello"
        return "__end__"

    g = StateGraph(QuoteState)
    for name, fn in (
        ("leggi_regole", leggi_regole),
        ("conta", conta),
        ("leggi_modello", leggi_modello),
        ("verifica_citazioni", verifica_citazioni),
    ):
        g.add_node(name, node(name, fn, d.tracer, d.limits))  # type: ignore[call-overload]
    g.add_edge(START, "leggi_regole")
    g.add_edge("leggi_regole", "conta")
    g.add_conditional_edges(
        "conta", after_check, {"leggi_regole": "leggi_regole", "leggi_modello": "leggi_modello", "__end__": END}
    )
    g.add_edge("leggi_modello", "verifica_citazioni")
    g.add_edge("verifica_citazioni", END)
    return g.compile()


def _unsure(x: RequestLine) -> bool:
    return any(f in ("qty_missing", "qty_weak", "qty_conflict", "family_unknown") for f in x.flags)


# pricer sub-graph -----------------------------------------------------------------------------------------------------
QTY_WHY = {
    "qty_missing": "quantità non indicata",
    "qty_multiple": "più quantità richieste",
    "qty_conflict": "due quantità diverse sulla stessa riga",
    "qty_weak": "quantità da verificare",
    "qty_approx": "quantità indicativa",
    "qty_article": "quantità da verificare",
    "repeated": "riga uguale a un'altra: va contata due volte?",
    "older_quote": "viene da un messaggio precedente citato",
    "qty_shift": "quantità su righe separate: verificare l'abbinamento",
    "qty_table": "tabella senza intestazione chiara: verificare la quantità",
    "qty_decimal": "virgola decimale o separatore di migliaia?",
    "unit_unknown": "unità di misura non riconosciuta",
    "model": "letta dal modello: da confermare",
    "reply": "dalla risposta del cliente: da confermare",
}
CONTEXT_WHY = "il messaggio ha parti non comprese"
KIND_WHY = "il messaggio non chiede chiaramente un prezzo"  # fmt: skip


def holding(reading: dict[str, Any], confirmed: list[str] | None = None) -> dict[int, list[str]]:
    """For each line, the open parts that hold it: those not confirmed that may concern it."""
    parts = [(part_id(u), u) for u in reading["unread"]]
    return {
        q["n"]: [i for i, u in parts if i not in (confirmed or []) and (not u.get("lines") or q["n"] in u["lines"])]
        for q in reading["lines"]
    }


def held_why(reading: dict[str, Any], parts: list[str], override: dict[str, Any] | None, kind_ok: bool) -> str:
    """Why a line may not be taken although nothing is wrong in the line itself. A person who decides the line itself, with these
    parts in front of him, releases it; a part that comes later holds it again."""
    if reading["kind"] != REQUEST and not kind_ok:
        return KIND_WHY
    return CONTEXT_WHY if set(parts) - set((override or {}).get("parts") or []) else ""


def line_view(x: RequestLine, m: Match, item: Item | None, override: dict[str, Any] | None, held: str = "") -> dict[str, Any]:
    """One row of the request as the rest of the flow sees it: the match, the quantity in the item's unit, what is open."""
    ov = override or {}
    out: dict[str, Any] = {"n": x.n, "text": x.text, "full": x.full, "quote": x.quote, "source": x.source, "code": x.code, "qty_asked": x.qty, "unit_asked": x.unit,
                           "flags": x.flags, "by": x.by, "delivery": x.delivery, **m.as_dict()}  # fmt: skip
    out["excluded"] = bool(ov.get("exclude"))
    out["person"] = bool(ov)
    qty: Decimal | None = None
    why = ""
    notes: list[str] = []
    if ov.get("qty"):
        qty = Decimal(str(ov["qty"]))
    elif x.qty is None:
        why = next((QTY_WHY[f] for f in x.flags if f in QTY_WHY), QTY_WHY["qty_missing"])
    elif item is not None:
        qty, notes = Q.to_item_unit(Decimal(x.qty), x.unit, item.unit, item.pack, item.family, item.attrs)
        if qty is None:
            why = notes[0]
        elif item.unit in ("PZ", "PA") and qty != qty.to_integral_value():
            qty, why = None, "quantità non intera"
        else:
            why = next((QTY_WHY[f] for f in x.flags if f in QTY_WHY), "")
    out["qty"] = None if qty is None else f"{qty.normalize():f}"
    out["qty_why"], out["qty_notes"] = why, notes
    out["held"] = "" if out["excluded"] else held
    out["sure"] = not out["excluded"] and m.status == M.OK and qty is not None and not why  # nothing wrong in the line itself
    out["ready"] = out["sure"] and not out["held"]
    return out


def _hold(row: dict[str, Any], held: str) -> dict[str, Any]:
    row["held"] = "" if row["excluded"] else held
    row["ready"] = row["sure"] and not row["held"]
    return row


def pricer_graph(d: Deps) -> Any:
    async def rules_for(state: dict[str, Any], ctx: Ctx) -> list[mem.Rule]:
        if d.load_rules is None or not state.get("customer_id"):
            return []
        ctx.allow("memory.read")
        rules: list[mem.Rule] = await d.load_rules(state["workspace"], state["customer_id"])
        return rules

    def chosen(sku: str) -> Match:
        item = d.catalogue.by_sku.get(sku)
        if item is None or not item.active:
            return Match(M.NOT_FOUND, None, f"L'articolo scelto {sku} non è più a catalogo.", how="person")
        return Match(M.OK, sku, "Scelto da una persona.", [M.Candidate(sku, item.desc, 1.0)], how="person")

    async def cerca(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        reading = Reading.from_dict(state["reading"])
        rules = await rules_for(state, ctx)
        overrides = state.get("overrides") or {}
        previous = state.get("matches") or {}
        holds = holding(state["reading"], state.get("confirmed"))
        found: dict[str, Any] = {}
        for x in reading.lines:
            key = str(x.n)
            ov = overrides.get(key) or {}
            if ov.get("sku"):
                m = chosen(ov["sku"])
            elif ov.get("exclude") and key in previous:
                m = Match(**{k: v for k, v in previous[key].items() if k in Match.__dataclass_fields__})
                m.candidates = [c if isinstance(c, M.Candidate) else M.Candidate(**c) for c in m.candidates]
            else:
                ctx.allow("catalogue.search")
                m = await d.matcher.match(x.text, code=x.code, rules=rules, heading=x.heading)
            held = held_why(state["reading"], holds[x.n], ov, bool(state.get("kind_ok")))
            found[key] = line_view(x, m, d.catalogue.by_sku.get(m.sku or ""), ov, held)
        if getattr(d.matcher.search, "degraded", ""):
            ctx.notes.append(str(d.matcher.search.degraded))
        ctx.notes.append(
            ", ".join(
                f"{sum(1 for v in found.values() if v['status'] == s)} {M.STATUS_IT[s]}"
                for s in M.STATUS_IT
                if any(v["status"] == s for v in found.values())
            )
        )
        return {"matches": found}

    async def contraddizioni(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        """What only the catalogue shows about a reading: the words nobody explains become an open part of the message."""
        reading = Reading.from_dict(state["reading"])
        rows = state["matches"]
        if "pricer_to_message" not in d.edges:
            return {}
        mail = Mail.from_dict(state["mail"])
        known = {(u["n"], u["why"]) for u in reading.unread}
        items = {x.n: d.catalogue.by_sku[rows[str(x.n)]["sku"]] for x in reading.lines if rows[str(x.n)]["status"] == M.OK}
        for x in reading.lines:
            row = rows[str(x.n)]
            if row["person"] or row["status"] == M.OK or not x.source:
                continue
            odd = [w for w in foreign(x.full) if w in row["unexplained"] or row["how"] != "code"]
            wanted, fams = A.parse(x.full), A.families(x.full)
            # without a quantity of its own even another size may be meant as a correction ("M10" under "500 viti TE M8x35")
            same = [n for n, i in items.items() if i.family in fams and (x.qty is None or not A.compare(wanted, i.attrs)[0])]
            found: list[tuple[str, list[int]]] = [(f"nella riga {x.n}, non compreso: {' '.join(odd)}", [])] if odd else []
            if same:  # "Viti: 5000" after "500 viti TE M8x35": a second request, or the first one again?
                found.append((f"la riga {x.n} può riferirsi alla riga {', '.join(map(str, same))}", sorted({x.n, *same})))
            for why, lines in found:
                if (x.source[0], why) not in known:
                    text = " / ".join(m.text.strip() for m in mail.lines if m.n in x.source)
                    reading.unread.append({"n": x.source[0], "text": text, "why": why, "lines": lines})
                    ctx.notes.append(why)
        if len(reading.unread) == len(state["reading"]["unread"]):
            return {}
        data = reading.as_dict()
        holds, ovs = holding(data, state.get("confirmed")), state.get("overrides") or {}
        kind_ok = bool(state.get("kind_ok"))
        matches = {k: _hold(dict(m), held_why(data, holds[int(k)], ovs.get(k), kind_ok)) for k, m in rows.items()}
        return {"reading": data, "best": data, "matches": matches}

    async def calcola(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        ctx.allow("price.compute")
        today = date.fromisoformat(state["today"])
        customer = _customer(d, state)
        reading = state["reading"]
        rows = {k: dict(v) for k, v in state["matches"].items()}
        priced: list[pricing.PricedLine] = []
        taken: dict[str, Decimal] = {}
        for row in rows.values():
            if not row["ready"]:
                continue
            item = d.catalogue.by_sku.get(row["sku"])
            try:
                if item is None:
                    raise pricing.PricingError(f"{row['sku']} non è più a catalogo")
                priced.append(
                    pricing.price_line(
                        row["n"],
                        item,
                        Decimal(row["qty"]),
                        customer,
                        today,
                        row["delivery"] or reading["delivery"],
                        taken.get(item.sku, Decimal(0)),
                    )
                )
                taken[item.sku] = taken.get(item.sku, Decimal(0)) + Decimal(priced[-1].qty)
            except pricing.PricingError as exc:
                row["ready"], row["sure"], row["qty_why"] = False, False, str(exc)
        for p in priced:
            rows[str(p.n)]["qty_why"] = ""
        items = {p.sku: d.catalogue.by_sku[p.sku] for p in priced}
        totals = pricing.totals(priced, items, customer, today)
        if state.get("customer_assigned"):  # otherwise anybody could give a stranger a good customer's discounts
            totals.needs_manager = True
            totals.internal.append("cliente assegnato a mano: serve un responsabile")
        return {"matches": rows, "quote": {"lines": [vars(p) for p in priced], "totals": totals.as_dict()}}

    async def verifica_totali(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        """The sums again, by a different route (integer cents), before anybody sees them."""
        ctx.allow("price.compute")
        q = state["quote"]
        t = q["totals"]
        cents = sum(int(Decimal(x["total"]) * 100) for x in q["lines"])
        taxable = cents + int(Decimal(t["handling"]) * 100) + int(Decimal(t["transport"]) * 100)
        vat = int((Decimal(taxable) * Decimal(t["vat_rate"]) / 100).quantize(Decimal(1), "ROUND_HALF_UP"))
        if (
            cents != int(Decimal(t["goods"]) * 100)
            or taxable != int(Decimal(t["taxable"]) * 100)
            or taxable + vat != int(Decimal(t["total"]) * 100)
        ):
            raise pricing.PricingError("i totali non quadrano")
        ctx.notes.append("totali ricalcolati: coincidono")
        return {}

    retry = RetryPolicy(max_attempts=3, initial_interval=0.2, retry_on=(psycopg.OperationalError,))
    g = StateGraph(QuoteState)
    g.add_node("cerca", node("cerca", cerca, d.tracer, d.limits), retry_policy=retry)  # type: ignore[call-overload]
    g.add_node("contraddizioni", node("contraddizioni", contraddizioni, d.tracer, d.limits))  # type: ignore[call-overload]
    g.add_node("calcola", node("calcola", calcola, d.tracer, d.limits))  # type: ignore[call-overload]
    g.add_node("verifica_totali", node("verifica_totali", verifica_totali, d.tracer, d.limits))  # type: ignore[call-overload]
    g.add_edge(START, "cerca")
    g.add_edge("cerca", "contraddizioni")
    g.add_edge("contraddizioni", "calcola")
    g.add_edge("calcola", "verifica_totali")
    g.add_edge("verifica_totali", END)
    return g.compile()


# main graph -----------------------------------------------------------------------------------------------------------
def quote_hash(state: dict[str, Any]) -> str:
    """What exactly a person approves: lines, amounts, recipient, exclusions. Any change gives another hash."""
    q = state["quote"]
    return digest(
        {
            "run": state["run_id"],
            "customer": state.get("customer_id"),
            "lines": q["lines"],
            "totals": q["totals"],
            "mail": q.get("mail"),
            "questions": q.get("question_mail"),
            "open": sorted(k for k, v in state["matches"].items() if not v["ready"] and not v["excluded"]),
            "held": sorted((k, v["held"]) for k, v in state["matches"].items()),
            "parts": [part_id(u) for u in state["reading"]["unread"]],
            "confirmed": sorted(state.get("confirmed") or []),
            "kind": [state["reading"]["kind"], bool(state.get("kind_ok"))],
            "replies": state.get("replies") or [],
            "message": digest(state["mail"]),
            "excluded": sorted(k for k, v in state["matches"].items() if v["excluded"]),
        }
    )[:32]


def build(d: Deps) -> StateGraph[Any]:
    def now() -> dict[str, str]:
        return {"today": d.today().isoformat()} if d.today else {}

    async def ingresso(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        mail = Mail.from_dict(state["mail"])
        out: dict[str, Any] = {
            "passes": 0,
            "reread": False,
            "confirmed": [],
            "kind_ok": False,
            "overrides": {},
            "replies": [],
            "revisions": 0,
            "feedback": [],
        }
        if not state.get("customer_id"):
            ctx.allow("customer.lookup")
            c = d.catalogue.by_domain.get(mail.domain)
            out["customer_id"] = c.id if c else None
        ctx.notes.append(f"cliente: {out.get('customer_id') or state.get('customer_id') or 'non riconosciuto'}")
        return out

    async def bozza(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        q = dict(state["quote"])
        rows = state["matches"].values()
        q["open"] = [r["n"] for r in rows if not r["ready"] and not r["excluded"]]
        q["excluded"] = [r["n"] for r in rows if r["excluded"]]
        asked = [(r["n"], drafting.question_for(r, d.catalogue)) for r in rows if not r["ready"] and not r["excluded"]]
        q["questions"] = [{"n": n, "text": text} for n, text in asked if text]
        shown = {**state, "quote": q}
        q["mail"] = list(drafting.quote_mail(shown, d.catalogue)) if q["lines"] else []
        q["question_mail"] = list(drafting.question_mail(shown, d.catalogue)) if q["questions"] else []
        q["date"] = state["today"]
        q["hash"] = quote_hash({**state, "quote": q})
        ctx.notes.append(f"{len(q['lines'])} righe pronte, {len(q['open'])} da decidere")
        return {"quote": q, "revisions": int(state.get("revisions") or 0) + 1}

    async def approvazione(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        q = state["quote"]
        decision = interrupt(
            {
                "type": "approvazione",
                "quote_hash": q["hash"],
                "open": q["open"],
                "needs_manager": q["totals"]["needs_manager"],
                "total": q["totals"]["total"],
            }
        )
        problem = refuse(state, decision)
        if not problem and decision["action"] == "approva":
            problem = await stale(state, ctx)
        if problem:  # never trust the caller: a decision that does not fit goes back to the person
            return {"decision": {"action": "ripeti", "why": problem}}
        return {"decision": decision}

    async def stale(state: dict[str, Any], ctx: Ctx) -> str:
        """Why the draft may no longer be sent as it is: the calendar, the catalogue or the memory changed since it was made."""
        q = state["quote"]
        if not q.get("mail"):
            return "la bozza è di una versione precedente del programma: ricalcolarla"
        ctx.allow("price.compute")
        today = d.today() if d.today else date.fromisoformat(state["today"])
        if q["totals"]["valid_until"] < today.isoformat():
            return "la bozza è scaduta: ricalcolarla"
        customer = _customer(d, state)
        taken: dict[str, Decimal] = {}
        again: list[pricing.PricedLine] = []
        for x in q["lines"]:
            row = state["matches"][str(x["n"])]
            item = d.catalogue.by_sku.get(x["sku"])
            try:
                if item is None:
                    raise pricing.PricingError("non è più a catalogo")
                again.append(
                    pricing.price_line(
                        x["n"],
                        item,
                        Decimal(x["qty_asked"]),
                        customer,
                        today,
                        row["delivery"] or state["reading"]["delivery"],
                        taken.get(x["sku"], Decimal(0)),
                    )
                )
            except pricing.PricingError as exc:
                return f"{x['sku']}: {exc}. Ricalcolare la bozza"
            taken[x["sku"]] = taken.get(x["sku"], Decimal(0)) + Decimal(again[-1].qty)
        if [vars(p) for p in again] != q["lines"]:
            changed = [a.sku for a, b in zip(again, q["lines"], strict=True) if vars(a) != b]
            return f"prezzi, disponibilità o date sono cambiati ({', '.join(changed[:3])}): ricalcolare la bozza"
        used = {r for x in q["lines"] for r in state["matches"][str(x["n"])].get("rule_ids") or []}
        if used and d.load_rules is not None:
            ctx.allow("memory.read")
            if used - {r.id for r in await d.load_rules(state["workspace"], state.get("customer_id"))}:
                return "una regola usata nella bozza è stata revocata: ricalcolarla"
        return ""

    async def correggi(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        dec = state["decision"]
        overrides = {k: dict(v) for k, v in (state.get("overrides") or {}).items()}
        out: dict[str, Any] = {**now(), "spent": _fresh(ctx)}
        seen = [part_id(u) for u in state["reading"]["unread"]]
        if dec.get("confirm"):
            out["confirmed"] = sorted({*(state.get("confirmed") or []), *dec["confirm"]})
            ctx.notes.append(f"{len(dec['confirm'])} parti non comprese lette da una persona")
        if dec.get("kind_ok"):
            out["kind_ok"] = True
            ctx.notes.append("una persona dice che è una richiesta di prezzo")
        if dec.get("customer_id") in d.catalogue.customers:
            out["customer_id"] = dec["customer_id"]
            out["customer_assigned"] = True
        for e in dec.get("edits", []):
            key = str(e["n"])
            row = state["matches"].get(key)
            if row is None:
                continue
            ov = overrides.setdefault(key, {})
            if e.get("exclude") is not None:
                ov["exclude"] = bool(e["exclude"])
                ov["declare"] = bool(e.get("declare"))  # tell the customer we do not sell it; otherwise it was not a request
            if e.get("sku"):
                ov["sku"] = e["sku"]
            if e.get("qty"):
                ov["qty"] = str(e["qty"])
            if e.get("sku") or e.get("qty") or e.get("keep"):
                ov["parts"] = seen  # decided with these parts in front of the person
            if not e.get("exclude") and (e.get("sku") or e.get("qty")) and ov.get("exclude"):
                ov["exclude"] = False
            ctx.notes.append(
                f"riga {key}: {e.get('sku') or ''} {e.get('qty') or ''}{' esclusa' if e.get('exclude') else ''}".strip()
            )
            customer_id = out.get("customer_id") or state.get("customer_id")
            if e.get("sku") and e["sku"] != row.get("sku") and customer_id and d.propose_rule is not None:
                for proposal in mem.propose(
                    row["full"], row["code"], e["sku"], [c["sku"] for c in row["candidates"]], d.catalogue
                ):
                    ctx.allow("memory.propose")
                    await d.propose_rule(
                        state["workspace"], customer_id, proposal, state["run_id"], dec.get("actor", ""), row["quote"]
                    )
        return {**out, "overrides": {k: v for k, v in overrides.items() if any(v.values())}}

    async def domanda(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        ctx.allow("outbox.write")
        subject, body = state["quote"]["question_mail"]
        sent = await _out(state, "domanda", subject, body, None)
        return {"question": {"lines": [x["n"] for x in state["quote"]["questions"]], "subject": subject, "body": body, **sent}}

    async def attesa_cliente(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        reply = interrupt({"type": "attesa_cliente", "lines": state["question"]["lines"]})
        return {"decision": reply}

    async def risposta_cliente(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        """The answer is read like a new message: it settles a line only when all of it is understood (answer.py)."""
        dec = state["decision"]
        if dec.get("action") == "chiudi":
            return {"outcome": "rifiutato"}
        text = str(dec.get("text", ""))
        if dec.get("mail"):  # what arrived, with the roles it was parsed into
            mail = Mail.from_dict(dec["mail"])
        else:  # typed in by a person
            mail = await asyncio.to_thread(parse, text[:20_000], received=state["today"])
            mail.subject = ""
            if len(text) > 20_000:
                mail.truncated = True
        mail.sender, mail.sender_name = state["mail"].get("sender", ""), state["mail"].get("sender_name", "")
        if mail.truncated:
            mail.notes.append("risposta tagliata: oltre il limite di lunghezza")
        reading = Reading.from_dict(state["reading"])
        rows = {int(k): m for k, m in state["matches"].items()}
        asked = [n for n in state["question"]["lines"] if n in rows]
        offered = {n: drafting.options_of(rows[n], d.catalogue) for n in asked}
        said = read_answer(mail, asked, rows, state["question"].get("subject", ""), state["question"].get("body", ""), offered)
        for x in reading.lines:
            if x.n in said.qty:
                x.qty, x.unit = said.qty[x.n]
                x.flags = [f for f in x.flags if f not in QTY_WHY]
            if x.n in said.words:
                x.text = f"{x.text} {said.words[x.n]}"[:300]
        for part in said.left:
            reading.unread.append(
                {
                    "n": 0,
                    "text": part,
                    "why": f"nella risposta {len(state.get('replies') or []) + 1} del cliente, non compreso",
                    "lines": [],
                }
            )
        ctx.notes.append(f"risposta: {len(said.words) + len(said.qty)} valori, {len(said.left)} parti non comprese")
        shown = "\n".join(x.text for x in mail.lines) or text
        data = reading.as_dict()
        return {
            "reading": data,
            "best": data,
            "replies": [*(state.get("replies") or []), shown],
            "spent": _fresh(ctx),
            **now(),
        }

    async def invio(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        """Sends exactly the text that was approved, unless something changed between the approval and now."""
        ctx.allow("outbox.write")
        key = _key(state, "preventivo")
        if d.find_sent is not None and (sent := await d.find_sent(state["run_id"], "preventivo", key)):
            return {"outcome": "inviato", "result": sent}  # written before the process died
        if why := await stale(state, ctx):
            ctx.notes.append(f"non inviato: {why}")
            return {"decision": {"action": "ricalcola", "why": f"Non inviata dopo l'approvazione: {why}"}, "outcome": ""}
        subject, body = state["quote"]["mail"]
        try:
            return {"outcome": "inviato", "result": await _out(state, "preventivo", subject, body, state["quote"])}
        except LateReply as exc:
            ctx.notes.append(f"non inviato: {exc}")
            return {"decision": {"action": "ricalcola", "why": f"Non inviata dopo l'approvazione: {exc}"}, "outcome": ""}

    def _key(state: dict[str, Any], kind: str) -> str:
        """Identity of a message, independent of how it is worded: a run sends one quote, and one question per round."""
        return "finale" if kind == "preventivo" else f"domanda-{len(state.get('replies') or [])}"

    async def _out(state: dict[str, Any], kind: str, subject: str, body: str, quote: dict[str, Any] | None) -> dict[str, Any]:
        key = _key(state, kind)
        if d.write_outbox is None:
            return {"id": key, "number": "PROVA"}
        sent: dict[str, Any] = await d.write_outbox(state, kind, state["mail"].get("sender", ""), subject, body, quote, key)
        return sent

    async def chiudi(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        kind = (state.get("reading") or {}).get("kind", OTHER)
        outcome = (
            "rifiutato"
            if (state.get("decision") or {}).get("action") == "rifiuta" or state.get("outcome") == "rifiutato"
            else "chiuso"
        )
        ctx.notes.append("rifiutato da una persona" if outcome == "rifiutato" else f"messaggio: {kind}")
        return {"outcome": outcome}

    def after_reader(state: dict[str, Any]) -> Literal["prezzatore", "chiudi"]:
        r = state["reading"]
        if r["kind"] in (REQUEST, UNSURE) or state.get("force"):
            return "prezzatore"  # even with no line: a person must see a request nobody could read
        return "chiudi"

    def after_approval(state: dict[str, Any]) -> str:
        return {
            "approva": "invio",
            "correggi": "correggi",
            "chiedi": "domanda",
            "rifiuta": "chiudi",
            "ricalcola": "correggi",
        }.get(state["decision"].get("action", ""), "approvazione")

    def after_answer(state: dict[str, Any]) -> Literal["prezzatore", "chiudi"]:
        return "chiudi" if state.get("outcome") == "rifiutato" else "prezzatore"

    g: StateGraph[Any] = StateGraph(QuoteState)

    def add(name: str, fn: Any, interrupts: bool = False) -> None:
        g.add_node(name, node(name, fn, d.tracer, d.limits, interrupts=interrupts))  # type: ignore[call-overload]

    add("ingresso", ingresso)
    g.add_node("lettore", reader_graph(d))
    g.add_node("prezzatore", pricer_graph(d))
    add("bozza", bozza)
    add("approvazione", approvazione, interrupts=True)
    add("correggi", correggi)
    add("domanda", domanda)
    add("attesa_cliente", attesa_cliente, interrupts=True)
    add("risposta_cliente", risposta_cliente)
    add("invio", invio)
    add("chiudi", chiudi)
    g.add_edge(START, "ingresso")
    g.add_edge("ingresso", "lettore")
    g.add_conditional_edges("lettore", after_reader, {"prezzatore": "prezzatore", "chiudi": "chiudi"})
    g.add_edge("prezzatore", "bozza")
    g.add_edge("bozza", "approvazione")
    g.add_conditional_edges(
        "approvazione",
        after_approval,
        {"invio": "invio", "correggi": "correggi", "domanda": "domanda", "chiudi": "chiudi", "approvazione": "approvazione"},
    )
    g.add_edge("correggi", "prezzatore")
    g.add_edge("domanda", "attesa_cliente")
    g.add_edge("attesa_cliente", "risposta_cliente")
    g.add_conditional_edges("risposta_cliente", after_answer, {"prezzatore": "prezzatore", "chiudi": "chiudi"})
    g.add_conditional_edges(
        "invio", lambda st: END if st.get("outcome") == "inviato" else "correggi", {END: END, "correggi": "correggi"}
    )
    g.add_edge("chiudi", END)
    return g


def _fresh(ctx: Ctx) -> dict[str, Any]:
    """The limit of calls is per visit: a person who corrects ten times has not started an endless loop."""
    ctx.spent["tool_calls"] = 0
    return ctx.spent


class LateReply(RuntimeError):
    """The customer wrote again between the approval and the sending."""


def refuse(state: dict[str, Any], decision: Any, today: str = "") -> str:
    """Why this decision cannot be taken now, or ''. Used before recording it and again inside the graph."""
    if not isinstance(decision, dict):
        return "decisione non valida"
    action = decision.get("action")
    if action not in ("approva", "correggi", "chiedi", "rifiuta", "ricalcola"):
        return "azione non prevista"
    if not decision.get("actor"):
        return "manca chi decide"
    q = state["quote"]
    if decision.get("quote_hash") != q["hash"]:
        return "la bozza è cambiata nel frattempo: ricaricare la pagina"
    if action == "approva":
        if q["open"]:
            return f"righe ancora da decidere: {', '.join(map(str, q['open']))}"
        if not q["lines"]:
            return "nessuna riga da quotare"
        if not state["mail"].get("sender"):
            return "manca l'indirizzo del cliente"
        parts = (state.get("reading") or {}).get("unread") or []
        if any(u.get("final") for u in parts):
            return "il messaggio ha parti che qui non si possono leggere: aprirle e rispondere a mano, o chiedere al cliente"
        open_parts = {part_id(u) for u in parts} - set(state.get("confirmed") or [])
        if open_parts != set(decision.get("ack_parts") or []):
            return "il messaggio ha parti non lette dal programma: confermare di averle controllate, una per una"
        if today and q["totals"]["valid_until"] < today:
            return "la bozza è scaduta: ricalcolarla"
        if q["totals"]["needs_manager"] and decision.get("role") != "responsabile":
            return "serve un responsabile: cliente non riconosciuto o assegnato a mano, o prezzo sotto il margine minimo"
    if action == "chiedi":
        if not q["questions"]:
            return "nessuna domanda da fare"
        if not state["mail"].get("sender"):
            return "manca l'indirizzo del cliente"
    if action == "correggi":
        edits = decision.get("edits")
        confirm = decision.get("confirm") or []
        if not isinstance(edits, list) or not (edits or confirm or decision.get("customer_id") or decision.get("kind_ok")):
            return "nessuna correzione"
        known = {part_id(u): u for u in state["reading"]["unread"]}
        if any(i not in known for i in confirm):
            return "una delle parti confermate non è di questo messaggio: ricaricare la pagina"
        if any(not confirmable(known[i]) for i in confirm):
            return (
                "una parte con numeri, negazioni o cambiamenti non si può confermare: va portata nelle righe o chiesta al cliente"
            )
        for e in edits:
            if str(e.get("n")) not in state["matches"]:
                return "riga inesistente"
            if e.get("qty"):
                try:
                    value = Decimal(str(e["qty"]))
                except InvalidOperation:
                    return "quantità non valida"
                if not value.is_finite() or not 0 < value <= pricing.MAX_QTY:
                    return "quantità non valida"
    return ""


__all__ = ["Deps", "QuoteState", "build", "quote_hash", "refuse"]
