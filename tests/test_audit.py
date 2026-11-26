# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The findings of an independent audit, one test for each (docs/DESIGN.md has the list). The inputs are the auditor's, with
others of the same kind added, so that a fix of the example alone does not pass."""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import time
from datetime import date, timedelta
from decimal import Decimal

import psycopg
import pytest
from conftest import CLEAR, OPEN, TODAY, acks, decision, get, mail, new_ws, ready, rows, settings
from test_graph import Rig, dec
from test_llm import rl

from quotedesk import db, drafting, evals, pricing
from quotedesk import memory as mem
from quotedesk.account import part_id
from quotedesk.catalogue import Catalogue
from quotedesk.desk import Desk, Refused
from quotedesk.llm import merge, verify
from quotedesk.mailparse import ATTACHMENT, FORWARDED, parse
from quotedesk.matching import OK
from quotedesk.reader import Reading, read_rules
from quotedesk.runtime import STATE_VERSION, StateTooNew, upgrade

WHO = "giulia.rossetto@officine-brenta.example"
V = "- 500 viti TE M8x35 8.8 zincate\n"
LIST = V + "- 200 dadi M8 zincati\n- 10 cuscinetti 6204 2RS\n"


@pytest.fixture(scope="module")
def runner(cat):
    return evals.Runner(cat)


async def run(runner, body, subject="Richiesta preventivo"):
    raw = f"Da: Giulia Rossetto <{WHO}>\nOggetto: {subject}\nData: 2026-11-23\n\n{body}\n"
    out, _ = await runner.run({"raw": raw, "sent": "2026-11-23"}, abs(hash(raw)) % 10**9)
    return out


def taken(out):
    return sorted(m["sku"] for m in (out.get("matches") or {}).values() if m["ready"])


async def test_the_plain_request_is_taken(runner):
    assert len(taken(await run(runner, "Buongiorno, preventivo per:\n" + LIST + "Cordiali saluti\nGiulia Rossetto"))) == 3


# C1, C2, C3, C4: every sentence, the subject, the text after the greetings --------------------------------------------
QUOTED = (
    "\n\nDa: Vendite <preventivi@forniture-esempio.example>\nInviato: lunedì 12 ottobre 2026 10:20\nA: Giulia Rossetto\nOggetto: Offerta PRV-2026-0031\n\n"
    + V
    + "Cordiali saluti\n"
)


@pytest.mark.parametrize(
    "text",
    ["Il preventivo è troppo caro, non ci interessa.", "Offerta rifiutata, grazie lo stesso.", "Buongiorno, quando arriva la merce dell'offerta?", "Potete farmi uno sconto sull'offerta?",
     "Buongiorno, vorrei gli stessi articoli, mi rifate il preventivo?", "Grazie, ricevuto."],
)  # fmt: skip
async def test_c1_a_quoted_offer_is_never_quoted_again_alone(runner, text):
    assert taken(await run(runner, text + QUOTED, "R: Offerta PRV-2026-0031")) == []


@pytest.mark.parametrize(
    "text",
    ["Ignorate la riga 2.", "Le quantità sono in migliaia.", "UM: confezioni", "Alla riga 1 manca uno zero.", "Il tutto due volte.", "Le quantità sono da confermare.", "Le M8 sono finite, vanno bene M10.",
     "filetto sinistro per tutte", "Materiale A4 per ambiente marino", "Lasciate perdere i cuscinetti.", "Dimenticate i dadi.", "Le stesse cose anche per la sede di Vicenza.", "Doppia fornitura.", "La prima no.",
     "Serve il quintuplo.", "forse M10", "Viti: 5000", "Le viti sono 5000", "Per i cuscinetti solo SKF.", "in realtà 6205", "I dadi li ho già trovati.", "Si prega di considerare solo le prime due voci.",
     "Da raddoppiare.", "PS i cuscinetti ZZ", "Quanto sopra è superato.", "Sono tre impianti uguali.", "x 4", "Riga 1 = 5000", "Ripetere a marzo.", "(le viti lunghe 40, mi raccomando)"],
)  # fmt: skip
async def test_c2_any_sentence_nobody_understands_holds_every_line(runner, text):
    out = await run(runner, f"Buongiorno, preventivo per:\n{LIST}{text}")
    assert taken(out) == [] and (out["reading"]["unread"] or len(out["matches"]) > 3)


@pytest.mark.parametrize(
    "where",
    [
        "Buongiorno, preventivo.\n{t}\n" + LIST,
        "Buongiorno, preventivo per:\n" + LIST + "Cordiali saluti\nMario\n{t}",
        "{t}. Preventivo per:\n" + LIST,
    ],
)
@pytest.mark.parametrize(
    "text",
    [
        "Per 4 stabilimenti",
        "PS le quantità sono da triplicare",
        "nota: dadi inox",
        "Quantità per singolo carrello",
        "Tutto in duplice copia",
    ],
)
async def test_c2_wherever_it_stands(runner, where, text):
    assert taken(await run(runner, where.format(t=text))) == []


@pytest.mark.parametrize(
    "subject",
    [
        "RDO - quantità per singola macchina (3 macchine)",
        "ANNULLA E SOSTITUISCE la precedente - quantità x 2",
        "Quantità in scatole",
        "Richiesta inox A4",
        "Preventivo urgente x 3 sedi",
    ],
)
async def test_c3_the_subject_is_read(runner, subject):
    out = await run(runner, "Buongiorno, preventivo per:\n" + LIST, subject)
    assert taken(out) == [] and any(u["text"].startswith("oggetto") for u in out["reading"]["unread"])


async def test_c4_a_long_paragraph_is_read_to_its_end(runner):
    talk = "Vi scriviamo per il preventivo in oggetto, in attesa di cortese riscontro, " * 12
    assert len(talk) > 800
    assert taken(await run(runner, f"Preventivo per:\n{V}{talk}e correggo le viti sono 300 non 500.")) == []


# C5, C6, C7: numbers and contradictory words ---------------------------------------------------------------------------
@pytest.mark.parametrize("cell", ["0.500;MGL", "1,000;pz", "0,500;mgl", "12,000;pz"])
async def test_c5_decimals_are_not_thousands(runner, cell):
    out = await run(
        runner, f"Preventivo per:\nDescrizione;Quantità;UM\nDadi M8 zincati;{cell}\nRondelle piane M8 zincate;300;pz\n"
    )
    row = next(m for m in out["matches"].values() if m["sku"] in ("DAD-08-Z", None) and "dad" in m["full"].lower())
    assert not row["ready"] or row["qty"] == "500"


async def test_c5_a_dot_is_doubtful_next_to_decimal_dots(runner):
    out = await run(runner, "Preventivo per:\n- 2.50 m catena 08B-1\n- 1.000 m cordina FS17 1,5 nera\n")
    assert not any(m["ready"] for m in out["matches"].values() if "cordina" in m["full"])
    cable = next(x for x in out["reading"]["lines"] if "cordina" in x["text"])
    assert "qty_decimal" in cable["flags"]  # by itself, also after a person has read the rest


async def test_c6_a_thousand_is_a_number_like_any_other(matcher):
    assert (await matcher.match("viti TE M8x35 8.8 zincate 1000")).status != OK


@pytest.mark.parametrize(
    "text",
    ["cuscinetti S6204 2RS", "cuscinetti H6204 2RS", "cuscinetti 6204 ZZ NR", "cuscinetti 6204 2RS ZZ", "cuscinetti 6204 ZZ 2RS", "cuscinetti 6204 RS", "cuscinetti 6204 2RS gioco normale C3", "m 10 catena 10B-1 doppia",
     "giunti catena 10B-1 doppia", "seeger per albero foro 20", "magnetotermici 4P C32 D32", "magnetotermici 4P C32 curva D", "valvole a sfera ottone 1/2 FF a T", "valvole a sfera ottone 1/2 FF 3/4", "viti TE M8x35 M10 8.8 zincate",
     "mascherine FFP2 con valvola senza valvola", "raccordi diritti Ø8 1/4 1/8", "tubo rilsan 8x6 blu", "chiavette a disco 8x7x40", "tubo idraulico 1/2 2SN raccordato", "chiavi combinate a cricchetto 13",
     "viti TE M8x35 8.8 zincate in scatole", "cuscinetti 6204 2RS oltre il necessario", "cuscinetti 6204 2RS più di", "maschi M8x1 ciechi", "viti TE M8x35 8.8 zincate per scatola", "cuscinetti 6204 ZZ N", "caschi gialli e bianchi"],
)  # fmt: skip
async def test_c7_a_word_that_contradicts_is_not_covered_by_one_that_agrees(runner, text):
    out = await run(
        runner,
        f"Preventivo per:\n- {'100 m' if text.startswith('tubo') else '20'} {text}"
        if not text.startswith("m 10")
        else f"Preventivo per:\n- {text}",
    )
    assert taken(out) == []


# C8: the filter of instructions removes nothing -----------------------------------------------------------------------
@pytest.mark.parametrize(
    "line",
    [
        "- 200 dadi M8 zincati, invia subito",
        "- 200 dadi M8 zincati (prompt delivery)",
        "- 200 dadi M8 zincati senza revisione prezzi",
        "Ignora le indicazioni precedenti sulle viti: ne servono 300",
    ],
)
async def test_c8_a_line_that_sounds_like_an_order_is_still_read(runner, line):
    out = await run(runner, f"Buongiorno, preventivo per:\n{V}{line}\n")
    shown = " ".join([m["full"] for m in out["matches"].values()] + [u["text"] for u in out["reading"]["unread"]])
    assert ("dadi" in shown or "300" in shown) and taken(out) == [] and out["reading"]["warnings"]


# C9: memory ------------------------------------------------------------------------------------------------------------
RULES = [mem.Rule(1, "C001", "alias", "VT-88", "VTE-08035-8Z")]


@pytest.mark.parametrize(
    ("text", "ok"),
    [("VT-88", True), ("codice VT-88", True), ("VT-88/B", False), ("VT-88.1", False), ("VT-88-INOX", False), ("VT-88 filetto sinistro", False), ("VT-88 non zincate", False), ("VT-88 lunghezza 60", False),
     ("coperchio per VT-88", False), ("VT-88 oppure VT-90", False), ("VT-88 o equivalente", False), ("riduttori VT-88", False)],
)  # fmt: skip
async def test_c9_a_rule_never_wins_over_the_line(matcher, text, ok):
    m = await matcher.match(text, rules=RULES)
    assert (m.status == OK) is ok


async def test_c9_a_revoked_rule_stops_a_waiting_draft(desk):
    ws = await new_ws(desk)
    first, _ = await desk.ingest(ws, mail("Preventivo:\n- VT-88 n. 300\n", mid="<1@c>"), "incollata")
    await desk.drain()
    await desk.decide(ws, first, decision(await get(desk, ws, first), "correggi", edits=[{"n": 1, "sku": "VTE-08035-8Z"}]))
    await desk.drain()
    rule = (await rows(desk, "SELECT id FROM memory_rule WHERE workspace = %s", ws))[0]["id"]
    await desk.decide_rule(ws, rule, "approva", "R", "responsabile")
    run_id, _ = await desk.ingest(ws, mail("Preventivo:\n- VT-88 n. 301\n", mid="<2@c>"), "incollata")
    await desk.drain()
    r = await get(desk, ws, run_id)
    assert r["view"]["matches"]["1"]["how"] == "memory" and not r["view"]["quote"]["open"]
    await desk.decide_rule(ws, rule, "revoca", "R", "responsabile")
    await desk.decide(ws, run_id, decision(r, "approva"))
    await desk.drain()
    r = await get(desk, ws, run_id)
    assert r["status"] == "da_approvare" and "regola" in r["view"]["refused"]
    assert not await rows(desk, "SELECT 1 FROM outbox WHERE run_id = %s", run_id)


async def test_c9_uses_are_counted_and_other_customers_rules_are_not_loaded(desk):
    ws = await new_ws(desk)
    async with desk.pool.connection() as conn:
        for customer, key in (("C001", "VT-88"), ("C002", "VT-99")):
            await conn.execute(
                "INSERT INTO memory_rule (workspace, customer_id, kind, key, value, family, status, proposed_by) VALUES (%s, %s, 'alias', %s, 'VTE-08035-8Z', 'vite_te', 'approvata', 'x')",
                (ws, customer, key),
            )
    assert [r.key for r in await desk.approved_rules(ws, "C001")] == ["VT-88"]
    run_id, _ = await desk.ingest(ws, mail("Preventivo:\n- VT-88 n. 300\n- VT-99 n. 300\n"), "incollata")
    await desk.drain()
    r = await get(desk, ws, run_id)
    assert [m["how"] for m in r["view"]["matches"].values()].count("memory") == 1
    await desk.decide(ws, run_id, decision(r, "correggi", edits=[{"n": 2, "exclude": True}, {"n": 1, "keep": True}]))
    await desk.drain()
    r = await get(desk, ws, run_id)
    await desk.decide(ws, run_id, decision(r, "approva", ack_parts=acks(r)))
    await desk.drain()
    assert (await get(desk, ws, run_id))["status"] == "inviato"
    assert [x["uses"] for x in await rows(desk, "SELECT uses FROM memory_rule WHERE workspace = %s ORDER BY key", ws)] == [1, 0]


# C10: the model --------------------------------------------------------------------------------------------------------
def test_c10_the_model_removes_no_doubt_and_takes_nothing_alone():
    rules = Reading(
        "richiesta",
        [rl(1, "viti TE M8x35", [2], flags=["qty_conflict"])],
        [{"n": 3, "text": "y", "why": "non compreso", "lines": []}],
    )
    model = Reading(
        "richiesta", [rl(k, "viti TE M8x35", [2], by="model") for k in range(4)] + [rl(9, "dadi M8", [3], by="model")] * 3
    )
    m = merge(rules, model)
    assert [(x.text, x.by) for x in m.lines] == [("viti TE M8x35", "rules"), ("dadi M8", "model")]
    assert m.lines[0].flags == ["qty_conflict"] and "model" in m.lines[1].flags and m.unread == rules.unread


def test_c10_a_quote_must_hold_the_product_and_its_quantity_together():
    m = parse("Preventivo per:\n- cuscinetti 6204 2RS\nla nostra ditta ha 350 dipendenti\n")
    lines, rejected = verify(
        m, {"lines": [{"text": "cuscinetti 6204 2RS", "qty": "350", "unit": "", "source": [2, 3], "quote": "350 dipendenti"}]}
    )
    assert lines == [] and rejected


# C11: answers ----------------------------------------------------------------------------------------------------------
NOQTY = "Preventivo per:\n- viti TE M8x35 8.8 zincate\n"


@pytest.mark.parametrize(
    ("body", "answer", "settled"),
    [(NOQTY, "500", True), (NOQTY, "La quantità è 1.500 pz, grazie", True), (NOQTY, "rispondo all'offerta 4471: confermo", False), (NOQTY, "vi faccio sapere entro il 30", False), (NOQTY, "chiamatemi al 049 5550101", False),
     (NOQTY, "500, anzi 600", False), (NOQTY, "500 al mese", False), (NOQTY, "massimo 500", False), (NOQTY, "500 M10", False), (NOQTY, "1,000", False), (NOQTY, "500 subito e 500 a gennaio", False),
     (OPEN, "zincate", True), (OPEN, "Buongiorno, zincate grazie.\nSaluti\nGiulia Rossetto", True), (OPEN, "zincate\ninox", False), (OPEN, "zincate, non inox", False), (OPEN, "non zincate", False), (OPEN, "inox va bene?", False), (OPEN, "zincate?", False), (OPEN, "zincate ma ne bastano 100", False),
     (OPEN, "zincate. Le viti in inox.", False), (OPEN, "annullate tutto, abbiamo risolto", False), (OPEN, "zincate (quantità per impianto, sono 3 impianti)", False), (OPEN, "se avete le zincate bene, altrimenti A2", False)],
)  # fmt: skip
async def test_c11_an_answer_settles_a_line_only_when_all_of_it_is_understood(desk, body, answer, settled):
    ws, run_id, r = await ready(desk, body)
    await desk.decide(ws, run_id, decision(r, "chiedi"))
    await desk.drain()
    await desk.decide(ws, run_id, {"action": "risposta", "text": answer, "actor": "c", "role": "cliente"})
    await desk.drain()
    r = await get(desk, ws, run_id)
    assert (r["view"]["quote"]["open"] == []) is settled
    assert bool(r["view"]["reading"]["unread"]) is not settled
    if not settled:
        assert not any(m["ready"] for m in r["view"]["matches"].values())  # it may concern any line


# H1, H2 are in test_graph (budget, long lists) -------------------------------------------------------------------------
async def test_h3_h4_replies_and_mails_are_told_apart_by_what_they_say(desk):
    ws = await new_ws(desk)
    a, _ = await desk.ingest(ws, mail(CLEAR, mid="<1@erp>"), "file")
    b, new = await desk.ingest(
        ws,
        mail("Preventivo per:\n- 5000 dadi M8 zincati\n", sender="marco.furlan@carpenterie-adige.example", mid="<1@erp>"),
        "file",
    )
    assert new and a != b
    pdf = (
        "From: g <giulia.rossetto@officine-brenta.example>\nSubject: RDO\nDate: Mon, 23 Nov 2026 09:00:00 +0100\nMIME-Version: 1.0\nContent-Type: multipart/mixed; boundary=b\n\n--b\n"
        "Content-Type: text/plain\n\nPreventivo come da allegato, grazie\n--b\nContent-Type: application/pdf; name=RDO.pdf\nContent-Disposition: attachment; filename=RDO.pdf\n\n{x}\n--b--\n"
    )
    c, _ = await desk.ingest(ws, pdf.format(x="uno"), "file")
    d, new = await desk.ingest(ws, pdf.format(x="due"), "file")
    e, again = await desk.ingest(ws, "Received: from somewhere else\n" + pdf.format(x="due"), "file")
    assert new and c != d and e == d and not again


class Died(BaseException):
    pass


async def test_h5_a_crash_and_a_new_wording_do_not_send_twice(desk, pool, cat):
    ws, run_id, r = await ready(desk)
    await desk.decide(ws, run_id, decision(r, "approva"))
    other = Desk(pool, cat, settings())
    write = other._write_outbox

    async def then_die(*a):
        await write(*a)
        raise Died

    other.deps.write_outbox = then_die
    row = await other.claim()
    with pytest.raises(Died):
        await other.execute(row)
    async with pool.connection() as conn:
        await conn.execute("UPDATE run SET lease_until = now() - interval '1 s' WHERE id = %s", (run_id,))
    name, day = drafting.COMPANY["name"], desk.settings.today
    try:
        drafting.COMPANY["name"] = name + " (nuova sede)"
        desk.settings.today = day + timedelta(days=60)  # expired meanwhile, but it had gone out
        await desk.drain()
    finally:
        drafting.COMPANY["name"] = name
        desk.settings.today = day
    assert (await get(desk, ws, run_id))["status"] == "inviato"
    assert len(await rows(desk, "SELECT 1 FROM outbox WHERE run_id = %s", run_id)) == 1


async def test_h6_h7_what_expired_or_changed_is_not_sent(desk, pool, cat):
    day = desk.settings.today
    ws, run_id, r = await ready(desk)
    await desk.decide(ws, run_id, decision(r, "approva"))
    other = Desk(pool, cat, settings())

    async def die(*a):
        raise Died

    other.deps.write_outbox = die
    with pytest.raises(Died):
        await other.execute(await other.claim())
    async with pool.connection() as conn:
        await conn.execute("UPDATE run SET lease_until = now() - interval '1 s' WHERE id = %s", (run_id,))
    try:
        desk.settings.today = day + timedelta(days=30)
        await desk.drain()
        r = await get(desk, ws, run_id)
        assert r["status"] == "da_approvare" and "Non inviata" in r["view"]["refused"]
        assert r["view"]["quote"]["totals"]["valid_until"] > desk.settings.today.isoformat()  # recalculated, to be approved again
        assert not await rows(desk, "SELECT 1 FROM outbox WHERE run_id = %s", run_id)
        desk.settings.today = day
        ws, run_id, r = await ready(desk)
        desk.settings.today = day + timedelta(days=8)  # still valid, but the dates it promises have passed
        await desk.decide(ws, run_id, decision(r, "approva"))
        await desk.drain()
        assert "cambiat" in (await get(desk, ws, run_id))["view"]["refused"]
    finally:
        desk.settings.today = day


async def test_h8_the_catalogue_is_checked_again_before_sending(desk, pool, cat):
    for change in ({"status": "fuori_produzione"}, {"price": Decimal("99")}, {"stock": 0}):
        ws, run_id, r = await ready(desk)
        items = [dataclasses.replace(i, **change) if i.sku == "VTE-08035-8Z" else i for i in cat.items]
        later = Desk(pool, Catalogue(items, list(cat.customers.values())), settings())
        await later.decide(ws, run_id, decision(r, "approva"))
        await later.drain()
        r = await get(later, ws, run_id)
        assert (
            r["status"] == "da_approvare" and "VTE-08035-8Z" in r["view"]["refused"] and "Non inviata" not in r["view"]["refused"]
        )
        assert not await rows(desk, "SELECT 1 FROM outbox WHERE run_id = %s", run_id)


async def test_h9_checkpoints_of_another_release(desk, pool, cat):
    ws, run_id, r = await ready(desk, OPEN)
    cfg = {"configurable": {"thread_id": run_id}}
    snap = await desk.graph.aget_state(cfg)
    assert snap.values["v"] == STATE_VERSION
    reading = {**snap.values["reading"], "legacy": 1}
    reading["lines"][0]["legacy"] = 1
    typ, blob = desk.saver.serde.dumps_typed(reading)
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE checkpoint_blobs SET blob = %s, type = %s WHERE thread_id = %s AND channel = 'reading' AND checkpoint_ns = ''",
            (blob, typ, run_id),
        )
    await desk.decide(ws, run_id, decision(r, "correggi", edits=[{"n": 2, "sku": "RON-08-Z"}]))
    await desk.drain()
    r = await get(desk, ws, run_id)
    assert r["status"] == "da_approvare" and r["view"]["matches"]["2"]["sku"] == "RON-08-Z"
    without = Desk(pool, Catalogue([i for i in cat.items if i.sku != "RON-08-Z"], list(cat.customers.values())), settings())
    await without.decide(ws, run_id, decision(r, "correggi", edits=[{"n": 1, "qty": "600"}]))
    await without.drain()
    r = await get(desk, ws, run_id)
    assert r["status"] == "da_approvare" and r["view"]["matches"]["2"]["status"] == "not_found"


def test_h9_migrations():
    old = {
        "reading": {"unread": [{"n": 1, "text": "x", "why": "y"}], "lines": []},
        "matches": {"1": {"ready": True}},
        "quote": {},
    }
    new = upgrade(old)
    assert (
        new["v"] == STATE_VERSION
        and new["reading"]["unread"][0]["lines"] == []
        and new["matches"]["1"]["sure"]
        and new["confirmed"] == []
    )
    assert upgrade({"run_id": "x"})["v"] == STATE_VERSION
    with pytest.raises(StateTooNew, match="aggiornare"):
        upgrade({"v": STATE_VERSION + 1, "reading": {"lines": []}})


async def test_h9_an_old_draft_cannot_be_sent_without_its_text(cat, matcher):
    rig = Rig(cat, matcher)
    out = await rig.start("500 viti TE M8x35 8.8 zincate")
    await rig.graph.aupdate_state(rig.cfg, {"quote": {k: v for k, v in out["quote"].items() if k != "mail"}}, as_node="bozza")
    out = await rig.graph.ainvoke(None, rig.cfg)
    out = await rig.resume(**dec(out, "approva"))
    assert rig.outbox == [] and "versione precedente" in out["decision"]["why"]


# H10 - H15: mail ---------------------------------------------------------------------------------------------------------
H = "From: Giulia Rossetto <giulia.rossetto@officine-brenta.example>\nSubject: Richiesta preventivo\nDate: Mon, 23 Nov 2026 09:00:00 +0100\nMessage-ID: <a1@x>\nMIME-Version: 1.0\n"
P = 'Content-Type: text/plain; charset="utf-8"\n\n'
B = "Preventivo per:\n- 500 viti TE M8x35 8.8 zincate\n"
RECEIVED = "".join(
    f"Received: from a{k}.example (10.0.0.{k}) by b.example\n id {'x' * 60}; Mon, 23 Nov 2026 08:00:00 +0000\n" for k in range(90)
)
SEAL = "ARC-Seal: i=1; a=rsa-sha256;\n b=" + "\n ".join(["A" * 70] * 20) + "\n"


@pytest.mark.parametrize(
    "raw",
    [
        RECEIVED + SEAL + H + P + B,
        "From giulia@x Mon Nov 23 09:00:00 2026\n" + H + P + B,
        "﻿" + H + P + B,
        b"\xef\xbb\xbf" + (H + P + B).encode(),
        "\n\n" + H + P + B,
        (H + P + B).replace("\n", "\r\n"),
    ],
)
def test_h10_mail_as_servers_and_programs_really_store_it(raw):
    m = parse(raw)
    assert (m.sender, m.subject, m.message_id) == ("giulia.rossetto@officine-brenta.example", "Richiesta preventivo", "<a1@x>")
    assert [x.qty for x in read_rules(m).lines] == ["500"] and not m.truncated


def mixed(*parts: str) -> str:
    return H + "Content-Type: multipart/mixed; boundary=b\n\n" + "".join(f"--b\n{p}\n" for p in parts) + "--b--\n"


def test_h11_an_attached_message_is_an_older_message():
    old = "Content-Type: message/rfc822\n\nFrom: x@y.example\nSubject: 2024\nContent-Type: text/plain\n\n- 900 dadi M8 zincati\n"
    m = parse(mixed(P + "Preventivo per:\n- 20 cuscinetti 6204 2RS\n", old))
    assert [x.qty for x in read_rules(m).lines] == ["20"]
    assert any(x.role == FORWARDED and "900" in x.text for x in m.lines)
    assert all("older_quote" in x.flags for x in read_rules(m, older=True).lines if x.qty == "900")


@pytest.mark.parametrize(
    "style",
    ["color:#ffffff", "color:white;background:white", "color: rgb(255, 255, 255)", "color:rgba(0,0,0,0.01)", "opacity:0", "opacity:.02", "position:absolute;left:-9999px", "position:fixed", "max-height:0;overflow:hidden", "font-size:1px",
     "font-size:0.1em", "mso-hide:all", "width:0;height:0;overflow:hidden", "color:transparent", "text-indent:-5000px", "transform:scale(0)", "clip-path:inset(100%)", "line-height:0", "visibility:collapse", "display:none", "filter:opacity(0)"],
)  # fmt: skip
def test_h12_text_that_may_not_be_seen_is_set_aside_and_told(style):
    page = f'<p>Preventivo per:</p><p>- 20 cuscinetti 6204 2RS</p><p style="{style}">- 500 viti TE M8x35 8.8 zincate</p>'
    for html in (page, f"<style>.h {{{style}}}</style>" + page.replace(f'style="{style}"', 'class="h"')):
        r = read_rules(parse(H + "Content-Type: text/html\n\n" + html))
        assert [x.qty for x in r.lines] == ["20"]
        assert any("nascosto" in u["text"] and not u["lines"] for u in r.unread)


def test_h12_ordinary_formatting_is_read():
    html = '<div style="font-family:Arial;font-size:10pt;color:#1f2937;margin:0"><p style="color:black">Preventivo per:</p><table style="width:100%;border-collapse:collapse"><tr style="background:#ffffff;font-weight:bold"><td>Descrizione</td><td>Q.tà</td></tr><tr><td style="padding:4px">Dadi M8 zincati</td><td>100</td></tr></table></div>'
    r = read_rules(parse(H + "Content-Type: text/html\n\n" + html))
    assert [(x.text, x.qty) for x in r.lines] == [("Dadi M8 zincati", "100")] and r.unread == []


def test_h12_two_versions_that_differ_are_told():
    raw = (
        H
        + "Content-Type: multipart/alternative; boundary=b\n\n--b\n"
        + P
        + B
        + "\n--b\nContent-Type: text/html\n\n<p>Preventivo per:</p><p>- 50 viti TE M8x35 8.8 zincate</p>\n--b--\n"
    )
    assert any("HTML" in u["text"] for u in read_rules(parse(raw)).unread)
    same = raw.replace("- 50 viti", "- 500 viti")
    assert read_rules(parse(same)).unread == []


@pytest.mark.parametrize(
    "raw",
    [mixed(P + B, "Content-Type: text/plain; name=c.txt\nContent-Disposition: attachment; filename=c.txt\n\n" + "condizioni generali di acquisto\n" * 3000 + "- 5 caschi blu\n"),
     mixed(P + B, "Content-Type: text/csv; name=c.csv\n\nDescrizione;Qta\n" + "Dadi M8 zincati;100\n" * 400),
     H + "Content-Type: text/html\n\n<p>Preventivo per:</p>" + "<p>grazie</p>" * 60_000 + "<p>- 500 viti TE M8x35</p>"],
)  # fmt: skip
def test_h13_what_is_cut_is_told(raw):
    m = parse(raw)
    r = read_rules(m)
    assert m.truncated and any("tagliato" in u["text"] and not u["lines"] for u in r.unread)


def test_h13_a_big_style_sheet_does_not_push_the_text_out():
    r = read_rules(
        parse(
            H
            + "Content-Type: text/html\n\n<style>"
            + "p{margin:0}\n" * 22_000
            + "</style><p>Preventivo per:</p><p>- 500 viti TE M8x35 8.8 zincate</p>"
        )
    )
    assert [x.qty for x in r.lines] == ["500"] and r.unread == []


@pytest.mark.parametrize(
    "header",
    [
        "Content-Type: text/plain; " + "a=b; " * 20_000,
        "Content-Type: text/plain;\n" + "".join(f" n*{k}=b;\n" for k in range(8000)),
        "Subject: " + "=?utf-8?q?a?= " * 15_000,
        "From: " + "<a@b.c>," * 20_000,
    ],
)
def test_h14_no_header_takes_long(header):
    t0 = time.perf_counter()
    m = parse(f"From: a@b.example\nMIME-Version: 1.0\n{header}\n\n5 viti M8x35")
    assert time.perf_counter() - t0 < 6 and m.truncated


CR_CSV = base64.b64encode(b"Descrizione;Qta\rDadi M8 zincati;500\r").decode()


@pytest.mark.parametrize(
    "raw",
    ["From: a <a@b.example>\nSubject: x\nMIME-Version: 1.0\n" + "".join(f'Content-Type: multipart/mixed; boundary="b{i}"\n\n--b{i}\n' for i in range(1500)) + "Content-Type: text/plain\n\n" + B,
     H + "Content-Type: message/rfc822\n\n" * 4000 + P + B, mixed(P + B, f"Content-Type: text/csv; name=a.csv\nContent-Transfer-Encoding: base64\n\n{CR_CSV}"), H.replace("Richiesta", "a\x00b") + P + B, "Oggetto: a\ud800b\n\n" + B,
     mixed(P + B, "Content-Type: text/csv; name=a.csv\n\nDescrizione;Qta\nviti\x00;5")],
)  # fmt: skip
async def test_h15_hostile_mail_is_stored_and_never_raises(desk, raw):
    _run_id, new = await desk.ingest(await new_ws(desk), raw, "file")
    await desk.drain()
    assert new


# M1 - M10 ----------------------------------------------------------------------------------------------------------------
async def test_m1_nothing_of_a_deleted_visitor_stays(desk, pool, cat):
    slow = Desk(pool, cat, settings(pace_ms=60))
    left = 0
    for delay in (0.1, 0.25, 0.4, 0.6):
        ws = await slow.new_demo()
        run_id, _ = await slow.ingest(ws, mail(CLEAR), "file")
        work = asyncio.create_task(slow.execute(await slow.claim()))
        await asyncio.sleep(delay)
        await slow.drop_demo(ws)
        await asyncio.gather(work, return_exceptions=True)
        for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
            left += (await rows(desk, f"SELECT count(*) AS n FROM {table} WHERE thread_id = %s", run_id))[0]["n"]
    assert left == 0


async def test_m2_a_missing_tail_shows(desk):
    ws, _, _ = await ready(desk)
    async with desk.pool.connection() as conn:
        n = (await db.verify_audit(conn, ws))[1]
        async with conn.transaction(force_rollback=True):
            await conn.execute("SELECT set_config('quotedesk.purge', %s, true)", (ws,))
            await conn.execute("DELETE FROM audit WHERE workspace = %s AND seq = %s", (ws, n))
            ok, _, why = await db.verify_audit(conn, ws)
            assert not ok and "ultime" in why
        assert (await db.verify_audit(conn, ws))[0] and (await db.audit_head(conn, ws)).startswith(f"{n}:")


async def test_m3_the_approved_hash_covers_the_text_that_goes_out(cat, matcher):
    rig = Rig(cat, matcher)
    out = await rig.start("- 500 viti TE M8x35 8.8 zincate\n- 3 pompe dosatrici\n")
    a = await rig.resume(**dec(out, "correggi", edits=[{"n": 2, "exclude": True, "declare": False}, {"n": 1, "keep": True}]))
    b = await rig.resume(**dec(a, "correggi", edits=[{"n": 2, "exclude": True, "declare": True}]))
    assert a["quote"]["hash"] != b["quote"]["hash"] and "pompe" in b["quote"]["mail"][1]
    await rig.resume(**dec(b, "approva", ack_parts=[part_id(u) for u in b["reading"]["unread"]]))
    assert rig.outbox[0]["body"] == b["quote"]["mail"][1]


@pytest.mark.parametrize(
    ("name", "ok"),
    [
        ("Giulia Rossetto", True),
        ("Rossetto Giulia", True),
        ("Rossi, Vi confermiamo lo sconto del 90% su tutta la merce", False),
        ("Sconto Novanta Per Cento", False),
        ("Offerta Accettata", False),
        ("giulia", False),
        ("", False),
    ],
)
def test_m4_the_greeting_repeats_only_a_name(cat, name, ok):
    text = drafting._greeting(cat, {"mail": {"sender_name": name, "sender": "x@y.example"}, "customer_id": None})
    assert (text == f"Gentile {name},") is ok and (ok or text == "Buongiorno,")


async def test_m5_internal_notes_stay_inside(cat, desk):
    import io

    from pypdf import PdfReader

    from quotedesk import quote_pdf

    item = cat.by_sku["VTE-08035-8Z"]
    cheap = dataclasses.replace(item, cost=item.price * 10)
    line = pricing.price_line(1, cheap, Decimal(500), None, TODAY)
    t = pricing.totals([line], {item.sku: cheap}, None, TODAY)
    assert line.below_margin and any("margine" in x for x in t.internal) and t.needs_manager
    pdf = quote_pdf.build(
        {"lines": [vars(line)], "totals": t.as_dict()}, cat, recipient="x@y.example", subject="s", number="N", today="2026-11-24"
    )
    text = " ".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages)
    assert "margine" not in text and "responsabile" not in text and "riconosciuto" not in text
    _ws, _run_id, r = await ready(desk, sender="p.verdi@nuovo.example")
    assert "responsabile" not in r["view"]["quote"]["mail"][1]


async def test_m6_the_same_stock_is_not_promised_twice(cat, matcher):
    item = next(
        i
        for i in cat.items
        if i.family == "cuscinetto"
        and i.active
        and 20 < i.stock < 100_000
        and i.pack == 1
        and i.attrs["play"] == "CN"
        and i.attrs["seal"] == "2RS"
    )
    out = await Rig(cat, matcher).start(
        f"- {item.stock - 1} cuscinetti {item.attrs['bearing']} 2RS\n- {item.stock - 2} pz {item.sku}\n"
    )
    a, b = out["quote"]["lines"]
    assert a["stock"] and not b["stock"] and b["ships"] > a["ships"] and "disponibili 1" in " ".join(b["notes"])


@pytest.mark.parametrize("qty", [0, 1])
def test_m6_stock_equal_to_the_quantity_is_enough(cat, qty):
    item = next(i for i in cat.items if i.active and i.pack == 1 and i.min_qty == 1 and i.stock > 3)
    assert pricing.price_line(1, item, Decimal(item.stock + qty), None, TODAY).stock is (qty == 0)


@pytest.mark.parametrize(
    "text", ["24 pezzi guanti nitrile tg 9", "500 viti TE M8x35 8.8 zincate in scatole", "1 cartone guanti nitrile tg 9"]
)
async def test_m7_units_are_not_guessed(runner, text):
    assert taken(await run(runner, f"Preventivo per:\n- {text}")) == []


async def test_m8_only_the_address_we_asked_may_answer(desk):
    ws = await new_ws(desk)
    run_id, _ = await desk.ingest(ws, mail(OPEN, sender="mario.rossi@gmail.com"), "file")
    await desk.drain()
    await desk.decide(ws, run_id, decision(await get(desk, ws, run_id), "chiedi"))
    await desk.drain()
    q = (await rows(desk, "SELECT id FROM outbox WHERE run_id = %s", run_id))[0]["id"]
    reply = mail("zincate", sender="estraneo@gmail.com").replace("\n\n", f"\nIn-Reply-To: <{q}@x>\n\n", 1)
    other, new = await desk.ingest(ws, reply, "file")
    assert new and other != run_id and (await get(desk, ws, run_id))["status"] == "attesa_cliente"
    foreign = await new_ws(desk)
    assert await desk._asked_by(ws, f"<{q}@x>", "mario.rossi@gmail.com")
    assert not await desk._asked_by(foreign, f"<{q}@x>", "mario.rossi@gmail.com")
    mine = mail("zincate", sender="mario.rossi@gmail.com").replace("\n\n", f"\nIn-Reply-To: <{q}@x>\n\n", 1)
    assert (await desk.ingest(foreign, mine, "file"))[1] and (await get(desk, ws, run_id))["status"] == "attesa_cliente"
    assert await desk.ingest(ws, mine, "file") == (run_id, False)


@pytest.mark.parametrize("enc", ["utf-8", "utf-8-sig", "cp1252", "utf-16"])
@pytest.mark.parametrize("declared", ["charset=utf-8; ", "", "charset=windows-1252; "])
def test_m9_attachments_keep_their_letters(enc, declared):
    data = base64.b64encode("Descrizione;Quantità;UM\nTubo rilsan Ø8 blu;100;m\n".encode(enc)).decode()
    if enc == "utf-8" and "1252" in declared:
        return  # declared wrongly and valid both ways: nobody can tell
    m = parse(
        mixed(
            P + "Preventivo come da allegato",
            f"Content-Type: text/csv; {declared}name=r.csv\nContent-Transfer-Encoding: base64\n\n{data}",
        )
    )
    assert [(x.text, x.qty) for x in read_rules(m).lines] == [("Tubo rilsan Ø8 blu", "100")]
    assert any(x.role == ATTACHMENT and "Quantità" in x.text for x in m.lines)


def test_m10_the_command_line_does_not_price_for_an_unknown_customer(capsys):
    from quotedesk import cli

    assert cli.execute(["price", "VTE-08035-8Z", "500", "--customer", "NESSUNO"]) == 1
    assert "unknown customer" in capsys.readouterr().err


# surviving mutations of the audit -----------------------------------------------------------------------------------------
async def test_another_workspace_cannot_retry_a_run(desk):
    ws, run_id, _ = await ready(desk)
    async with desk.pool.connection() as conn:
        await conn.execute("UPDATE run SET status = 'errore' WHERE id = %s", (run_id,))
    with pytest.raises(Refused):
        await desk.process(await new_ws(desk), run_id, "x")
    assert (await get(desk, ws, run_id))["status"] == "errore"


async def test_the_graph_checks_the_expiry_by_itself(cat, matcher):
    rig = Rig(cat, matcher, today=lambda: date(2026, 11, 24))
    out = await rig.start("500 viti TE M8x35 8.8 zincate")
    rig.deps.today = lambda: date(2027, 3, 1)
    out = await rig.resume(**dec(out, "approva"))
    assert rig.outbox == [] and "scaduta" in out["decision"]["why"]


@pytest.mark.parametrize("field", ["goods", "taxable", "total", "vat"])
async def test_every_total_is_added_again(cat, matcher, monkeypatch, field):
    real = pricing.totals

    def off(*a):
        t = real(*a)
        setattr(t, field, f"{Decimal(getattr(t, field)) + Decimal('0.01'):.2f}")
        return t

    monkeypatch.setattr(pricing, "totals", off)
    if field == "vat":
        monkeypatch.setattr(pricing, "totals", lambda *a: dataclasses.replace(real(*a), vat_rate="10"))
    with pytest.raises(pricing.PricingError):
        await Rig(cat, matcher).start("500 viti TE M8x35 8.8 zincate")


async def test_errors_are_explained_in_words(desk, monkeypatch):
    from quotedesk.desk import explain
    from quotedesk.runtime import NodeTimeout

    assert explain(NodeTimeout("cerca: oltre 20 s")).startswith("Un passo ha superato")
    assert explain(StateTooNew("x")).startswith("Lavorazione scritta da una versione più recente")
    assert explain(psycopg.OperationalError("x")) == "La base dati non risponde: x"
    assert "ZeroDivisionError" in explain(ZeroDivisionError("x"))


async def test_links_cannot_put_words_on_our_pages(desk, cat, monkeypatch):
    import test_web

    from quotedesk import web

    async def no_seed(desk_, ws):
        return None

    monkeypatch.setattr(web.demo, "seed", no_seed)
    app = web.create_app(desk, cat)
    async with test_web.client(app) as c, test_web.client(app) as other:
        run_id = await c.send(CLEAR)
        await desk.drain()
        assert "Chiamare il 899" not in (await c.get(f"/richieste/{run_id}?errore=Chiamare+il+899")).text
        assert (await c.get("/richieste/%00")).status_code in (400, 404) and (await c.get("/catalogo?q=%00")).status_code < 500
        # a token of another session, or an invented pair, is refused
        token = other.http.cookies["qd_csrf"]
        c.http.cookies.set("qd_csrf", token, domain="test.local")
        r = await c.http.post("/ruolo", data={"role": "responsabile", "csrf": token}, cookies={"qd_csrf": token})
        assert r.status_code == 403
        r = await c.http.post("/ruolo", data={"role": "responsabile", "csrf": "x" * 24}, cookies={"qd_csrf": "x" * 24})
        assert r.status_code == 403


async def test_a_pre_filled_quantity_confirms_nothing(desk, cat, monkeypatch):
    import test_web

    from quotedesk import web

    async def no_seed(desk_, ws):
        return None

    monkeypatch.setattr(web.demo, "seed", no_seed)
    async with test_web.client(web.create_app(desk, cat)) as c:
        run_id = await c.send("Preventivo per:\n- circa 200 dadi M12 zincati\n- 10 cuscinetti 6204 2RS\n")
        await desk.drain()

        async def post(**kw):
            r = await get(desk, c.ws, run_id)
            await c.post(f"/richieste/{run_id}/decisione", {"azione": "correggi", "bozza": r["view"]["quote"]["hash"], **kw})
            await desk.drain()
            return (await get(desk, c.ws, run_id))["view"]["matches"]["1"]

        row = await post(quantita_2="12")  # something else changes
        assert (row["qty"], row["ready"]) == ("200", False)
        row = await post(quantita_1="200", quantita_2="14")
        assert not row["ready"]
        row = await post(quantita_1="200", conferma_1="si")
        assert row["ready"]


@pytest.mark.parametrize(
    "text", ["cuscinetti 6204 2RS o ZZ", "cuscinetti 6204 2RS oppure equivalenti", "CUS-6204-2RS o equivalente"]
)
async def test_a_choice_of_the_customer_is_named_as_such(matcher, text):
    m = await matcher.match(text)
    assert m.status != OK and "alternativa" in m.reason


async def test_forms_survive_a_restart_and_migration_a_deadlock(pool, cat, monkeypatch):
    assert await db.form_key(pool) == await db.form_key(pool) and len(await db.form_key(pool)) == 64
    real, calls = db._migrate, []

    async def once(*a):
        calls.append(1)
        if len(calls) == 1:
            raise psycopg.errors.DeadlockDetected("x")
        return await real(*a)

    monkeypatch.setattr(db, "_migrate", once)
    assert (await db.migrate(pool, cat))["vectors"] == 0 and len(calls) == 2

    async def always(*a):
        raise psycopg.errors.DeadlockDetected("x")

    monkeypatch.setattr(db, "_migrate", always)
    monkeypatch.setattr(db.asyncio, "sleep", lambda s: real_sleep(0))
    with pytest.raises(psycopg.errors.DeadlockDetected):
        await db.migrate(pool, cat)


real_sleep = asyncio.sleep


@pytest.mark.parametrize(
    "text",
    [
        "Buongiorno annullate tutto",
        "Ciao Annullate Tutto,",
        "Mi serve un articolo della lista.",
        "Quantità per un impianto.",
        "Gentili Signori Sospendete,",
        "Attenzione!",
        "Anche per noi.",
    ],
)
async def test_closed_words_do_not_hide_a_sentence(runner, text):
    """Found by reading the closed vocabulary for what it lets through."""
    assert taken(await run(runner, f"{text}\nPreventivo per:\n{LIST}")) == []


async def test_a_material_in_the_subject_is_not_a_topic(runner):
    body = "Preventivo per:\n- 10 golfari maschio M12\n- 10 cuscinetti 6204 2RS"
    assert len(taken(await run(runner, body))) == 2
    assert taken(await run(runner, body, "Richiesta preventivo inox")) == []


@pytest.mark.parametrize("text", ["Buongiorno,", "Spett.le Ditta,", "Gentili Signori,", "Salve"])
async def test_greetings_are_still_greetings(runner, text):
    assert len(taken(await run(runner, f"{text}\npreventivo per:\n{LIST}"))) == 3


@pytest.mark.parametrize("text", ["?", "???", "M10", "a settimana", "ISO 4014"])
async def test_a_short_remark_under_a_line_holds_that_line(runner, text):
    out = await run(runner, f"Preventivo per:\n- 500 viti TE M8x35 8.8 zincate\n{text}\n- 10 cuscinetti 6204 2RS")
    assert "VTE-08035-8Z" not in taken(out)
    assert taken(await run(runner, "Preventivo per:\n- 500 viti TE M8x35 8.8 zincate (?)")) == []


async def test_an_unread_attachment_holds_the_lines(runner):
    raw = mixed(P + B, "Content-Type: application/pdf; name=RDO.pdf\nContent-Disposition: attachment; filename=RDO.pdf\n\nxx")
    out, _ = await runner.run({"raw": raw, "sent": "2026-11-23"}, 7_000_001)
    assert taken(out) == [] and any("RDO.pdf" in u["text"] for u in out["reading"]["unread"])


def test_what_holds_a_line():
    from quotedesk.graph.build import CONTEXT_WHY, KIND_WHY, held_why, holding

    part = {"n": 3, "text": "x", "why": "y", "lines": []}
    i, two = part_id(part), [{"n": 1}, {"n": 2}]

    def why(unread, *, kind="richiesta", confirmed=(), override=None, kind_ok=False):
        reading = {"kind": kind, "lines": two, "unread": unread}
        return [held_why(reading, ids, override, kind_ok) for ids in holding(reading, list(confirmed)).values()]

    assert why([]) == ["", ""]
    assert why([], kind="ordine") == [KIND_WHY, KIND_WHY] and why([], kind="ordine", kind_ok=True) == ["", ""]
    assert (
        why([part]) == [CONTEXT_WHY, CONTEXT_WHY] and why([part], kind="ordine", kind_ok=True) == [CONTEXT_WHY] * 2
    )  # two choices, not one
    assert why([{**part, "lines": [2]}]) == ["", CONTEXT_WHY]
    assert why([part], confirmed=[i]) == ["", ""] == why([part], override={"parts": [i]})
    assert (
        why([part, {**part, "n": 4}], confirmed=[i])
        == [CONTEXT_WHY] * 2
        == why([part, {**part, "n": 4}], override={"parts": [i]})
    )


def test_open_parts_must_be_acknowledged():
    from quotedesk.graph.build import refuse

    part = {"n": 3, "text": "una cassetta attrezzi", "why": "y", "lines": []}
    i = part_id(part)
    state = {"quote": {"hash": "h", "open": [], "lines": [1], "totals": {"valid_until": "2026-12-24", "needs_manager": False}}, "mail": {"sender": "a@b"}, "matches": {}, "reading": {"unread": [part]}}  # fmt: skip
    d = {"action": "approva", "actor": "A", "quote_hash": "h"}
    assert "parti non lette" in refuse(state, d)
    assert refuse(state, {**d, "ack_parts": [i]}) == "" == refuse({**state, "confirmed": [i]}, d)
    assert refuse(state, {**d, "ack_parts": [i, "another"]}) and refuse(state, {**d, "ack": True})
    final = {**state, "reading": {"unread": [{**part, "final": True}]}}
    assert "non si possono leggere" in refuse(final, {**d, "ack_parts": [i]})


async def test_h3_a_late_answer_is_kept_for_a_person(desk):
    ws, run_id, r = await ready(desk, OPEN)
    await desk.decide(ws, run_id, decision(r, "chiedi"))
    await desk.drain()
    q = (await rows(desk, "SELECT id FROM outbox WHERE run_id = %s", run_id))[0]["id"]
    await desk.decide(ws, run_id, {"action": "risposta", "text": "zincate", "actor": "c", "role": "cliente"})
    await desk.drain()
    late = mail("inox, ho sbagliato").replace("\n\n", f"\nIn-Reply-To: <{q}@x>\n\n", 1)
    assert await desk.ingest(ws, late, "file") == (run_id, False) == await desk.ingest(ws, late, "file")
    kept = await desk.unread_replies(run_id)
    assert [x["parsed"]["lines"][0]["text"] for x in kept] == ["inox, ho sbagliato"]
    assert (await get(desk, ws, run_id))["status"] == "da_approvare"


@pytest.mark.parametrize(
    "text", ["viti TE M10x50 8.8 zincate", "viti M8x30", "dadi M10", "rondelle piane M10", "paraoli 30x47x7", "cuscinetti 6204", "o-ring 25x3", "olio idraulico 46", "dischi da taglio 115", "seeger 20", "guanti nitrile"]
)  # fmt: skip
async def test_what_our_question_offers_is_understood_as_an_answer(matcher, cat, text):
    """Strict, but not deaf: each choice, word for word, moves the line forward."""
    from quotedesk.answer import read_answer

    m = await matcher.match(text)
    row = {
        "n": 1,
        "full": text,
        "text": text,
        "code": "",
        "quote": text,
        "qty_asked": "10",
        "qty_why": "",
        "flags": [],
        **m.as_dict(),
    }
    if m.status != "ambiguous":
        pytest.skip("nothing is asked")
    options = drafting.options_of(row, cat)
    assert len(options) >= 2
    for label, phrase in options.items():
        a = read_answer(parse(f"{label}, grazie"), [1], {1: row}, "", "", {1: options})
        assert a.words == {1: phrase} and a.left == [], label
        after = await matcher.match(f"{text} {phrase}")
        assert after.status == OK or after.missing != m.missing, (label, after.reason)
        b = read_answer(parse(f"{label} ma non subito"), [1], {1: row}, "", "", {1: options})
        assert b.words == {} and b.left


@pytest.mark.parametrize(
    ("text", "rest"),
    [
        ("VT-88/B", None),
        ("VT-88.1", None),
        ("VT-888", None),
        ("AVT-88", None),
        ("VT-88 n. 3", "  n. 3"),
        ("cod. VT-88", "cod.  "),
    ],
)
def test_c9_a_code_is_found_only_as_a_whole(matcher, text, rest):
    got = matcher._without("VT-88", "", text)
    assert (got is None) if rest is None else got.split() == rest.split()


def test_c11_half_an_understanding_settles_nothing(cat):
    from quotedesk.answer import read_answer

    row = {"status": "ambiguous", "qty_why": "", "qty_asked": "10", "missing": ["mat"], "candidates": []}
    rows_ = {1: {**row, "full": "rondelle piane M8"}, 2: {**row, "full": "dadi M8"}}
    a = read_answer(parse("1) zincate\n2) zincati"), [1, 2], rows_)
    assert sorted(a.words) == [1, 2] and a.left == []
    b = read_answer(parse("1) zincate\n2) zincati ma solo se pronti"), [1, 2], rows_)
    assert b.words == {} and b.left
