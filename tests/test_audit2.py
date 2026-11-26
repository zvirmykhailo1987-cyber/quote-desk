# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The findings N1 to N15 of the second audit, with the auditor's inputs and others of the same kind."""

from __future__ import annotations

import asyncio

import pytest
from conftest import CLEAR, OPEN, acks, decision, get, keep, mail, ready, rows
from test_audit import H, P, mixed, run, taken

from quotedesk import evals
from quotedesk.account import (
    CLOSINGS,
    GREETINGS,
    OPENINGS,
    SUBJECTS,
    account,
    closed_line,
    confirmable,
    contact_line,
    odd,
    part_id,
    who,
)
from quotedesk.desk import Desk, Refused
from quotedesk.graph import build as G
from quotedesk.mailparse import parse
from quotedesk.reader import read_rules


@pytest.fixture(scope="module")
def runner(cat):
    return evals.Runner(cat)


BASE = "Buongiorno, preventivo per:\n- 500 viti TE M8x35 8.8 zincate\n- 10 cuscinetti 6204 2RS\n"
END = "Grazie\nGiulia Rossetto\n"


async def test_the_plain_message_is_still_taken(runner):
    assert len(taken(await run(runner, BASE + END + "Officine Brenta S.r.l. - Tel. 049 555 0101"))) == 2


CONTACTS = """50000 pezzi
Via la seconda riga, grazie
Via tutto
cf 200
C.F. 300 viti in tutto
Largo alle M10
Corso 5
P.IVA 10 cuscinetti
interno 5000000
www.x.it/annullate-tutto
annullate@tutto.it
Via le viti 2, 35100 Padova (XX)""".splitlines()
PEOPLE = """Annullate. Giulia
Triplicare, Ufficio Acquisti
Egregio Dott. Bianchi sospendete tutto.
ANNULLATE TUTTO GIULIA
Sospendere - Giulia Rossetto
Doppio Giulia
Gentile Sig. Rossi annullate tutto, grazie
Grazie, Raddoppiate""".splitlines()
WORDS = """La viteria ce l'abbiamo.
Quantità per la linea
UM: pz
Quantità in m.
Le quantità per l'impianto.
Il materiale lo abbiamo.
Prezzo per cento
Offerta per 2 forniture
Abbiamo materiale in magazzino fine
Fine fornitura.
R 2
Rif. 5000
Commessa 3
Consegna entro il 30/11, 250 pz""".splitlines()
FOOTERS = [
    "Annullate tutto.",
    "Raddoppiate tutto.",
    "Eliminate la prima",
    "Ai sensi di quanto indicato le informazioni sono errate, raddoppiate.",
]


@pytest.mark.parametrize("text", [*CONTACTS, *PEOPLE, *WORDS, *FOOTERS])
async def test_n1_n2_n3_n4_no_segment_is_accepted_in_part(runner, text):
    for body in (
        BASE + text + "\n" + END,
        BASE + END + text + "\n",
        f"Buongiorno,\n{text}\npreventivo per:\n" + BASE.partition("\n")[2] + END,
        BASE + END + "Prima di stampare, pensa all'ambiente.\n" + text + "\n",
        BASE.rstrip("\n") + ", " + text + "\n" + END,
    ):
        out = await run(runner, body)
        ready_rows = [m for m in out["matches"].values() if m["ready"]]
        assert not ready_rows or (len(out["matches"]) > 2 and "VTE-08035-8Z" not in taken(out)), body
    assert "VTE-08035-8Z" not in taken(await run(runner, BASE + END, f"Preventivo: {text}"))


def test_n3_the_list_has_no_free_place():
    """No entry holds a number, a name of goods outside the subjects, or a word that changes anything."""
    for k in GREETINGS | OPENINGS | CLOSINGS | SUBJECTS:
        assert not any(c.isdigit() for c in k), k
    for k in OPENINGS:
        assert confirmable({"n": 1, "text": k.replace("abbiamo bisogno", ""), "why": ""}), k


@pytest.mark.parametrize(
    ("line", "ok"),
    [("Giulia Rossetto", True), ("Ing. Giulia Rossetto", True), ("Rossetto", True), ("Officine Brenta S.r.l.", True), ("Ufficio Acquisti - Officine Brenta S.r.l.", True), ("Tel. 049 555 0101", True), ("Cell. +39 347 1234567", True),
     ("P.IVA 01234567890", True), ("giulia.rossetto@officine-brenta.example", True), ("www.officine-brenta.example", True), ("Via Roma 12, 35100 Padova (PD)", True), ("35100 Padova (PD)", True),
     ("Tel. 500", False), ("Tel. 0444 12", False), ("Tel. 049 viti", False), ("P.IVA 10", False), ("altro@tutto.it", False), ("Via tutto", False), ("Via Roma 12", False), ("Via Roma 12, 35100 Padova (ZZ)", False), ("Annullate Rossetto", False), ("Ufficio Annullamenti", False)],
)  # fmt: skip
def test_n1_a_contact_line_has_a_strict_form(line, ok):
    assert contact_line(line, who(parse(mail("x")))) is ok


def test_n1_a_name_stands_only_after_a_closing():
    me = who(parse(mail("x")))
    assert closed_line("Grazie, Rossetto", me) == "closing" and closed_line("Buongiorno, Rossetto", me) == "" == closed_line(
        "Rossetto", me
    )


async def test_the_older_message_is_a_part_of_its_own(runner):
    out = await run(runner, BASE + END + chr(10) + "> vecchia richiesta" + chr(10) + "> 5 caschi blu")
    assert taken(out) == []
    part = next(u for u in out["reading"]["unread"] if "caschi" in u["text"])
    assert "vecchia richiesta" in part["text"] and not confirmable(part)


def test_n2_a_display_name_is_no_instruction():
    for name in ("Raddoppiate Tutto", "Annulla Giulia", "Giulia Cinquecento Viti Zincate"):
        me = who(parse(f"Da: {name} <giulia.rossetto@officine-brenta.example>\nOggetto: x\n\nx"))
        assert not any(
            w in me.names for w in ("raddoppiate tutto", "annulla giulia", "annulla", "giulia cinquecento viti zincate")
        )


def test_n1_the_signature_is_one_block_after_a_closing():
    def left(body):
        m = parse(mail(body))
        return [u.text for u in account(m, read_rules(m), older=False)]

    assert left(BASE + END + "Officine Brenta S.r.l.\nTel. 049 555 0101\n") == []
    assert left(BASE + "Giulia Rossetto\n") == ["Giulia Rossetto"]  # no closing before it
    assert left(BASE + END + "altro\nTel. 049 555 0101\n") == ["altro", "Tel. 049 555 0101"]  # the block ended


@pytest.mark.parametrize(
    "answer",
    ["zincate\nLe informazioni contenute in questo messaggio sono riservate.\nPS: le viti non servono piu, annullatele\n", "zincate, per la linea", "zincate per il cantiere", "zincate\nla viteria ce l'abbiamo", "zincate\n50000 pezzi",
     "zincate\nAnnullate. Giulia", "zincate\nGrazie\nVia la seconda riga", "zincate\n> e raddoppiate le viti", "riga 2: zincate", "riga 1: zincate", "punto 1) zincate", "zincate ❌", "zincate\n❌", "❌ zincate", "zincate\nGrazie\n✂"],
)  # fmt: skip
async def test_n5_n13_an_answer_goes_through_the_same_function(desk, answer):
    ws, run_id, r = await ready(desk, OPEN)
    await desk.decide(ws, run_id, decision(r, "chiedi"))
    await desk.drain()
    q = (await rows(desk, "SELECT id FROM outbox WHERE run_id = %s", run_id))[0]["id"]
    raw = mail(answer, subject="R: Chiarimento").replace("\n\n", f"\nIn-Reply-To: <{q}@x>\n\n", 1)
    assert await desk.ingest(ws, raw, "file") == (run_id, False)
    await desk.drain()
    view = (await get(desk, ws, run_id))["view"]
    assert not any(m["ready"] for m in view["matches"].values()) and view["reading"]["unread"]


@pytest.mark.parametrize(
    ("answer", "settled"),
    [
        ("1) zincate\n2) inox A2", True),
        ("riga 1: zincate\nriga 2: inox A2", False),
        ("punto 1: zincate\npunto 2: inox A2", False),
    ],
)
async def test_n13_only_our_own_numbers_point_at_a_line(desk, answer, settled):
    ws, run_id, r = await ready(
        desk, "Preventivo per:\n- 10 cuscinetti 6204 2RS\n- 400 rondelle piane M8\n- 300 rondelle piane M10\n"
    )
    await desk.decide(ws, run_id, decision(r, "chiedi"))
    await desk.drain()
    q = (await rows(desk, "SELECT id FROM outbox WHERE run_id = %s", run_id))[0]["id"]
    await desk.ingest(ws, mail(answer, subject="R: Chiarimento").replace("\n\n", f"\nIn-Reply-To: <{q}@x>\n\n", 1), "file")
    await desk.drain()
    got = [m["sku"] for m in (await get(desk, ws, run_id))["view"]["matches"].values()]
    assert got == (["CUS-6204-2RS", "RON-08-Z", "RON-10-A2"] if settled else ["CUS-6204-2RS", None, None])


async def test_n5_our_question_quoted_back_is_no_new_text(desk):
    ws, run_id, r = await ready(desk, OPEN)
    await desk.decide(ws, run_id, decision(r, "chiedi"))
    await desk.drain()
    q = (await rows(desk, "SELECT id, body FROM outbox WHERE run_id = %s", run_id))[0]
    quoted = "\n".join("> " + x for x in q["body"].splitlines())
    raw = mail("zincate\nGrazie\n\nIl 24/11/2026 alle 10:20 Giulia Rossetto ha scritto:\n" + quoted, subject="R: Chiarimento")
    await desk.ingest(ws, raw.replace("\n\n", f"\nIn-Reply-To: <{q['id']}@x>\n\n", 1), "file")
    await desk.drain()
    view = (await get(desk, ws, run_id))["view"]
    assert all(m["ready"] for m in view["matches"].values()) and view["reading"]["unread"] == []


# N6 - N8 ------------------------------------------------------------------------------------------------------------------
async def asked(desk, body=OPEN):
    ws, run_id, r = await ready(desk, body)
    await desk.decide(ws, run_id, decision(r, "chiedi"))
    await desk.drain()
    q = (await rows(desk, "SELECT id FROM outbox WHERE run_id = %s ORDER BY at", run_id))[-1]["id"]
    return ws, run_id, r, q


def reply(q, text, mid="<r@c>"):
    return mail(text, subject="R: Chiarimento", mid=mid).replace("\n\n", f"\nIn-Reply-To: <{q}@x>\n\n", 1)


async def test_n6_a_stale_page_decides_nothing(desk):
    ws, run_id, old, q = await asked(desk, OPEN + "Per cantiere Xyz.\n")
    await desk.ingest(ws, reply(q, "Scusate, annullate la riga delle viti."), "file")
    await desk.drain()
    for edits in ([], [{"n": 2, "sku": "RON-08-Z"}]):
        with pytest.raises(Refused, match="pagina"):
            await desk.decide(ws, run_id, decision(old, "correggi", edits=edits, confirm=acks(old)))
    r = await get(desk, ws, run_id)
    assert old["view"]["quote"]["hash"] != r["view"]["quote"]["hash"] and old["page"] != r["page"]
    with pytest.raises(Refused, match="pagina"):  # the new draft with the old page is refused as well
        await desk.decide(ws, run_id, {**decision(r, "correggi", edits=[{"n": 1, "keep": True}]), "page": old["page"]})


async def test_n6_the_hash_covers_parts_holds_and_confirmations(cat, matcher):
    from test_graph import Rig, dec

    rig = Rig(cat, matcher)
    a = await rig.start("10 cuscinetti 6204 2RS\n\nuna cassetta attrezzi")
    b = await rig.resume(**dec(a, "correggi", edits=[], confirm=[part_id(a["reading"]["unread"][0])]))
    assert a["quote"]["hash"] != b["quote"]["hash"]
    state = dict(b)
    for change in (
        {"reading": {**b["reading"], "unread": []}},
        {"confirmed": []},
        {"kind_ok": True},
        {"replies": ["x"]},
        {"mail": {**b["mail"], "subject": "altro"}},
    ):
        assert G.quote_hash({**state, **change}) != b["quote"]["hash"]


async def test_n7_a_late_answer_stops_a_stale_approval(desk):
    ws, run_id, _, q = await asked(desk)
    await desk.ingest(ws, reply(q, "zincate", "<a@c>"), "file")
    await desk.drain()
    r = await get(desk, ws, run_id)
    assert r["view"]["quote"]["open"] == []
    await desk.ingest(ws, reply(q, "ANNULLATE TUTTO", "<b@c>"), "file")
    with pytest.raises(Refused, match="pagina"):
        await desk.decide(ws, run_id, decision(r, "approva"))
    r = await get(desk, ws, run_id)
    late = [x["id"] for x in await desk.unread_replies(run_id)]
    for ack in (
        {},
        {"ack_parts": late},
        {"ack_replies": ["a-0"]},
        {"ack": True},
    ):  # one acknowledgement does not stand for another
        with pytest.raises(Refused, match=r"fuori tempo|non lette"):
            await desk.decide(ws, run_id, decision(r, "approva", **ack))
    await desk.decide(ws, run_id, decision(r, "approva", ack_replies=late))
    await desk.drain()
    assert (await get(desk, ws, run_id))["status"] == "inviato"


async def test_n7_an_answer_between_approval_and_sending_stops_it(desk):
    ws, run_id, _, q = await asked(desk)
    await desk.ingest(ws, reply(q, "zincate", "<a@c>"), "file")
    await desk.drain()
    await desk.decide(ws, run_id, decision(await get(desk, ws, run_id), "approva"))  # recorded, not yet executed
    await desk.ingest(ws, reply(q, "ANNULLATE TUTTO", "<b@c>"), "file")
    await desk.drain()
    r = await get(desk, ws, run_id)
    assert r["status"] == "da_approvare" and "risposta" in r["view"]["refused"]
    assert not await rows(desk, "SELECT 1 FROM outbox WHERE run_id = %s AND kind = 'preventivo'", run_id)


async def test_n8_an_answer_survives_a_crash_while_it_is_stored(desk, monkeypatch):
    ws, run_id, _, q = await asked(desk)

    class Died(BaseException):
        pass

    real = Desk._record

    async def die(self, *a):
        await real(self, *a)
        raise Died

    monkeypatch.setattr(Desk, "_record", die)
    with pytest.raises(Died):
        await desk.ingest(ws, reply(q, "zincate"), "file")
    monkeypatch.setattr(Desk, "_record", real)
    assert await rows(desk, "SELECT 1 FROM reply WHERE run_id = %s", run_id) == []  # nothing half done
    assert (await get(desk, ws, run_id))["status"] == "attesa_cliente"
    assert await desk.ingest(ws, reply(q, "zincate"), "file") == (run_id, False)
    await desk.drain()
    r = await get(desk, ws, run_id)
    assert r["view"]["matches"]["2"]["sku"] == "RON-08-Z" and await desk.unread_replies(run_id) == []


async def test_n8_the_operator_and_the_customer_at_once(desk):
    ws, run_id, _, q = await asked(desk)
    page = (await get(desk, ws, run_id))["page"]
    typed = {"action": "risposta", "actor": "Op", "role": "operatore", "text": "inox A2", "page": page}
    done = await asyncio.gather(
        desk.decide(ws, run_id, typed), desk.ingest(ws, reply(q, "zincate"), "file"), return_exceptions=True
    )
    await desk.drain()
    r, late = await get(desk, ws, run_id), await desk.unread_replies(run_id)
    if isinstance(done[0], Refused):  # the customer was first
        assert r["view"]["matches"]["2"]["sku"] == "RON-08-Z" and late == []
    else:  # the operator was: the answer is there to be read, not used, not lost
        assert r["view"]["matches"]["2"]["sku"] == "RON-08-A2" and len(late) == 1
    used = await rows(desk, "SELECT used FROM reply WHERE run_id = %s", run_id)
    assert [x["used"] for x in used] == [late == []]


async def test_h3_an_answer_to_an_old_question_is_not_applied_to_the_new_one(desk):
    ws, run_id, _, first = await asked(desk)
    await desk.ingest(ws, reply(first, "non saprei", "<a@c>"), "file")
    await desk.drain()
    await desk.decide(ws, run_id, decision(await get(desk, ws, run_id), "chiedi"))
    await desk.drain()
    assert (await get(desk, ws, run_id))["status"] == "attesa_cliente"
    await desk.ingest(ws, reply(first, "zincate", "<b@c>"), "file")  # to the first question, while the second waits
    await desk.drain()
    assert (await get(desk, ws, run_id))["status"] == "attesa_cliente"
    assert len(await desk.unread_replies(run_id)) == 1


# N9 -----------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "may"),
    [("per il reparto ci servono", True), ("prezzi netti per favore", True), ("una cassetta attrezzi completa", True), ("Le quantità sono in migliaia", False), ("annullate le viti", False), ("non zincate", False), ("500 pezzi", False),
     ("il doppio", False), ("per ogni nastro", False), ("per ognuna delle macchine", False), ("TUTTO INOX", False), ("correggo quanto scritto", False), ("altrettante", False), ("solo le prime", False), ("raddoppiare", False), ("la seconda no", False),
     ("idem per Verona", False), ("anche inox?", False), ("togliete i dadi", False), ("le viti le abbiamo", False)],
)  # fmt: skip
def test_n9_what_may_be_confirmed(text, may):
    assert confirmable({"n": 1, "text": text, "why": "", "lines": []}) is may
    assert not confirmable({"n": 1, "text": text, "why": "", "lines": [], "final": True})
    assert not confirmable({"n": 1, "text": text, "why": "", "lines": [], "strict": True})


async def test_n9_each_part_is_confirmed_by_itself_and_shown_in_full(desk):
    long = "Vi informiamo che " + "il nostro reparto produzione si trasferira presto " * 9 + "e quindi triplicate i cuscinetti."
    ws, run_id, r = await ready(desk, CLEAR + f"una cassetta attrezzi\nper il reparto montaggio\n{long}\n")
    parts = {u["text"]: part_id(u) for u in r["view"]["reading"]["unread"]}
    assert long in parts and len(parts) == 3  # whole
    with pytest.raises(Refused, match="numeri, negazioni o cambiamenti"):
        await desk.decide(ws, run_id, decision(r, "correggi", edits=[], confirm=list(parts.values())))
    await desk.decide(ws, run_id, decision(r, "correggi", edits=[], confirm=[parts["una cassetta attrezzi"]]))
    await desk.drain()
    r = await get(desk, ws, run_id)
    assert r["view"]["confirmed"] == [parts["una cassetta attrezzi"]] and not any(
        m["ready"] for m in r["view"]["matches"].values()
    )
    r = await keep(desk, ws, run_id)  # what cannot be waved through goes through the lines, one by one
    assert all(m["ready"] for m in r["view"]["matches"].values())
    await desk.decide(ws, run_id, decision(r, "approva", ack_parts=acks(r)))
    await desk.drain()
    assert (await get(desk, ws, run_id))["status"] == "inviato"


async def test_n9_the_kind_of_message_is_a_choice_of_its_own(desk):
    body = "Buongiorno,\nvi elenchiamo una cassetta attrezzi\n- 500 viti TE M8x35 8.8 zincate\n- 10 cuscinetti 6204 2RS\n"
    ws, run_id, r = await ready(desk, body, subject="Elenco")
    assert r["view"]["reading"]["kind"] != "richiesta"
    r2 = await keep(desk, ws, run_id)
    assert not any(m["ready"] for m in r2["view"]["matches"].values())
    await desk.decide(ws, run_id, decision(r2, "correggi", edits=[], kind_ok=True))
    await desk.drain()
    assert all(m["ready"] for m in (await get(desk, ws, run_id))["view"]["matches"].values())


async def test_n9_what_nobody_can_read_here_is_held_for_good(desk):
    raw = mixed(P + "Preventivo per:\n- 10 cuscinetti 6204 2RS\n", "Content-Type: application/pdf; name=RDO.pdf\n\nx").replace(
        "<a1@x>", "<n9@x>"
    )
    ws, run_id, r = await ready(desk)
    run_id, _ = await desk.ingest(ws, raw, "file")
    await desk.drain()
    r = await keep(desk, ws, run_id)
    assert r["view"]["quote"]["open"] == []
    with pytest.raises(Refused, match="non si possono leggere"):
        await desk.decide(ws, run_id, decision(r, "approva", ack_parts=acks(r)))


async def test_n9_a_part_that_comes_later_holds_again(desk):
    ws, run_id, r = await ready(desk, OPEN + "una cassetta attrezzi\n")
    await desk.decide(ws, run_id, decision(r, "correggi", edits=[{"n": 1, "keep": True}]))
    await desk.drain()
    r = await get(desk, ws, run_id)
    assert r["view"]["matches"]["1"]["ready"]
    await desk.decide(ws, run_id, decision(r, "chiedi"))
    await desk.drain()
    q = (await rows(desk, "SELECT id FROM outbox WHERE run_id = %s", run_id))[0]["id"]
    await desk.ingest(ws, reply(q, "zincate e poi vi dico"), "file")
    await desk.drain()
    assert not (await get(desk, ws, run_id))["view"]["matches"]["1"]["ready"]


# N10 - N14 ----------------------------------------------------------------------------------------------------------------
L = "<p>Buongiorno, preventivo per:</p><p>- 500 viti TE M8x35 8.8 zincate</p><p>- 10 cuscinetti 6204 2RS</p>"
HIDE = [
    "<style>@import url(x.css);</style><p>{t}</p>",
    '<p style="background:#000;color:#000">{t}</p>', '<p style="font:0/0 a">{t}</p>', '<p style="margin-left:-9999px">{t}</p>', '<p style="color:yellow;background:yellow">{t}</p>', '<p style="color:#888;background:#888">{t}</p>',
    '<p style="max-width:0">{t}</p>', '<p style="-webkit-text-fill-color:transparent">{t}</p>', '<p style="-webkit-text-security:disc">{t}</p>', '<p style="padding:9999px">{t}</p>', '<details><summary>x</summary>{t}</details>',
    "<select><option>{t}</option></select>", "<textarea>{t}</textarea>", '<p style="text-decoration-line:line-through">{t}</p>', '<font color="#fefefe">{t}</font>', '<p hidden>{t}</p>', "<svg><text>{t}</text></svg>",
    '<style>p[title=q]{{display:none}}</style><p title="q">{t}</p>', "<style>@media screen{{.z{{display:none}}}}</style><p class=z>{t}</p>", '<p style="clip:rect(0,0,0,0)">{t}</p>', '<p style="text-transform:none;mso-hide:all">{t}</p>',
]  # fmt: skip


@pytest.mark.parametrize("html", HIDE)
async def test_n10_formatting_that_may_hide_text_is_told(runner, html):
    for shown in (
        L + html.format(t="- 800 dadi M8 zincati"),
        L.replace("- 10 cuscinetti 6204 2RS", "x") + html.format(t="- 10 cuscinetti 6204 2RS"),
    ):
        out, _ = await runner.run(
            {"raw": H + "Content-Type: text/html\n\n" + shown, "sent": "2026-11-23"}, abs(hash(shown)) % 10**9
        )
        assert taken(out) == []
        assert any(
            u["text"].startswith(("formattazione", "testo nascosto")) and not confirmable(u) for u in out["reading"]["unread"]
        )


async def test_n10_ordinary_html_is_still_taken(runner):
    html = (
        '<html><body><div style="font-family:Arial;font-size:10pt;color:#222222;margin:0">'
        + L
        + "<p>Grazie<br>Giulia Rossetto</p></div></body></html>"
    )
    out, _ = await runner.run({"raw": H + "Content-Type: text/html\n\n" + html, "sent": "2026-11-23"}, 8_000_001)
    assert len(taken(out)) == 2


@pytest.mark.parametrize(
    "html",
    [
        L + "<p>Annullate tutto, abbiamo risolto.</p>",
        L.replace("zincate", "brunite"),
        "<p>Buongiorno, annullate la richiesta, grazie</p>",
        L.replace("500", "x").replace("10 cusc", "500 cusc").replace("x viti", "10 viti"),
        L.replace("2RS", "ZZ"),
    ],
)
async def test_n11_two_versions_that_differ_in_a_word_are_told(runner, html):
    plain = "Buongiorno, preventivo per:\n- 500 viti TE M8x35 8.8 zincate\n- 10 cuscinetti 6204 2RS\n"
    raw = (
        H
        + "Content-Type: multipart/alternative; boundary=b\n\n--b\n"
        + P
        + plain
        + "\n--b\nContent-Type: text/html\n\n"
        + html
        + "\n--b--\n"
    )
    out, _ = await runner.run({"raw": raw, "sent": "2026-11-23"}, abs(hash(html)) % 10**9)
    assert taken(out) == [] and any("HTML" in u["text"] for u in out["reading"]["unread"])
    if "10 viti" not in html:
        assert any("solo HTML:" in u["text"] for u in out["reading"]["unread"])  # which words
    same = raw.replace(html, L)
    assert len(taken((await runner.run({"raw": same, "sent": "2026-11-23"}, 8_000_002 + abs(hash(html)) % 1000))[0])) == 2


def test_n12_parts_beyond_the_limit_are_told():
    raw = mixed(
        P + "Preventivo per:\n- 10 cuscinetti 6204 2RS\n",
        *["Content-Type: text/plain; name=a.txt\n\nciao"] * 320,
        "Content-Type: text/plain; name=z.txt\n\nannullate tutto",
    )
    r = read_rules(parse(raw))
    assert any("tagliato" in u["text"] and u["final"] for u in r.unread)


@pytest.mark.parametrize(
    "text",
    [
        "50 cuscinetti 6204 2RS per 2",
        "50 cuscinetti 6204 2RS 2",
        "ca 500 viti TE M8x35 8.8 zincate",
        "500 viti TE M8x35 8.8 zincate in m",
        "500 viti TE M8x35 8.8 zincate per stabilimento",
        "500 per stabilimento viti TE M8x35 8.8 zincate",
        "50 cuscinetti 6204 2RS per 4",
    ],
)
async def test_n14_no_number_or_unit_is_explained_by_a_name(runner, text):
    assert taken(await run(runner, f"Preventivo per:\n- {text}\n")) == []


@pytest.mark.parametrize("cell", ["01.000", "001,500", "1,000"])
async def test_n14_odd_numbers_are_asked(runner, cell):
    out = await run(runner, f"Preventivo per:\nDescrizione;Quantità;UM\nDadi M8 zincati;{cell};pz\n")
    assert taken(out) == []
    row = next(iter(out["matches"].values()))
    assert row["qty_why"] or row["qty"] is None


def test_n15_the_eval_counts_what_a_confirmation_really_releases(cat):
    """Lines that are in no row and lines of other mail are counted beside the confirmations."""
    case = {
        "id": "1",
        "kind": "richiesta",
        "customer_id": None,
        "lines": [
            {"text": t, "qty": "1", "unit": "", "expect": "ok", "sku": s, "skus": [s], "why": "", "qty_item": "1"}
            for t, s in (("cuscinetti 6204 2RS", "CUS-6204-2RS"), ("qualcosa di perso", "VTE-08035-8Z"))
        ],
    }
    other = {"id": "2", "kind": "altro", "customer_id": None, "lines": []}

    def out(unread, kind="richiesta"):
        line = {
            "n": 1,
            "text": "cuscinetti 6204 2RS",
            "qty": "1",
            "unit": "",
            "flags": [],
            "heading": "",
            "code": "",
            "source": [1],
            "quote": "",
        }
        return {
            "reading": {"kind": kind, "lines": [line], "unread": unread, "warnings": []},
            "matches": {
                "1": {"n": 1, "ready": False, "sure": True, "held": "x", "sku": "CUS-6204-2RS", "qty": "1", "excluded": False}
            },
            "quote": {},
        }

    soft = [{"n": 2, "text": "una cassetta attrezzi", "why": "x", "lines": []}]
    hard = [{"n": 2, "text": "il doppio", "why": "x", "lines": []}]
    r = evals.score([case, other], [out(soft), out(soft, "da_verificare")], cat)["after_confirmations"]
    assert (
        r["messages"],
        r["lines_right"],
        r["asked_lines_in_no_row_of_those_messages"],
        r["lines_of_other_mail_after_also_saying_it_is_a_request"],
    ) == (1, 1, 1, 1)
    s = evals.score([case], [out(hard)], cat)
    assert s["after_confirmations"]["messages"] == 0 and s["held_until_decided_one_by_one"]["lines_right_as_read"] == 1


SYMBOLS = ["❌", "🙅", "✂", "⏸", "≠", "×", "%", "$$", "👍"]
SYMBOL_ROWS = [
    "- 10 cuscinetti 6204 2RS ❌",
    "- 10 cuscinetti 6204 2RS ➕",
    "- 10 cuscinetti 6204 2RS ≠",
    "- >10 cuscinetti 6204 2RS",
    "- < 10 cuscinetti 6204 2RS",
    "- -10 cuscinetti 6204 2RS",
    "- \u221210 cuscinetti 6204 2RS",
]


@pytest.mark.parametrize("text", SYMBOLS)
async def test_a_symbol_is_no_decoration(runner, text):
    """Found by the coordinator after the audits: a part made of symbols was skipped before anybody looked at it."""
    for body in (BASE + text + "\n" + END, BASE + END + text + "\n", "Buongiorno " + text + "\n" + BASE + END):
        out = await run(runner, body)
        assert not taken(out), body
        assert any(text in u["text"] and not (confirmable(u) and text in "❌🙅✂⏸≠👍") for u in out["reading"]["unread"]), body


@pytest.mark.parametrize("row", SYMBOL_ROWS)
async def test_a_symbol_in_a_row_holds_the_lines(runner, row):
    assert not taken(await run(runner, f"Buongiorno, preventivo per:\n- 500 viti TE M8x35 8.8 zincate\n{row}\n{END}"))


@pytest.mark.parametrize(
    "text", ["-----", "=====", "***", "...", "_____", "!!!", "•", "▪ 10 pz", "a -> b", "<a@b.example>", "città"]
)
def test_ordinary_marks_are_not_odd(text):
    assert not odd(text)


async def test_a_rule_before_the_signature_is_still_taken(runner):
    assert len(taken(await run(runner, BASE + END + "-----\nOfficine Brenta S.r.l."))) == 2
