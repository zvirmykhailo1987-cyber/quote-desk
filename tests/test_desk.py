# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The service on real Postgres: once-only mail, recorded decisions, the outbox, memory, the audit chain, leases."""

from __future__ import annotations

import asyncio

import psycopg
import pytest
from conftest import CLEAR, OPEN, decision, get, mail, new_ws, ready, rows, settings
from psycopg.types.json import Jsonb

from quotedesk import accounts, db, demo
from quotedesk.desk import Desk, Refused
from quotedesk.runtime import ToolDenied


async def act(desk, ws, run_id, action, role="operatore", **kw):
    await desk.decide(ws, run_id, decision(await get(desk, ws, run_id), action, role, **kw))
    await desk.drain()
    return await get(desk, ws, run_id)


# mail in -------------------------------------------------------------------------------------------------------------
async def test_the_same_mail_twice_is_one_run(desk):
    ws = await new_ws(desk)
    a, new_a = await desk.ingest(ws, mail(CLEAR, mid="<m1@x>"), "incollata")
    b, new_b = await desk.ingest(ws, mail(CLEAR, mid="<m1@x>"), "incollata")
    odd, new_odd = await desk.ingest(ws, mail(CLEAR + "altro testo", mid="<m1@x>"), "incollata")
    assert new_odd and odd != a  # some programs give two mails the same Message-ID: neither may be swallowed
    c, new_c = await desk.ingest(ws, mail(CLEAR), "incollata")
    d, new_d = await desk.ingest(ws, mail(CLEAR), "incollata")  # no Message-ID: the content is
    assert (a, new_a, new_b) == (b, True, False) and (c, new_c, new_d) == (d, True, False) and a != c
    other = await new_ws(desk)
    e, new_e = await desk.ingest(other, mail(CLEAR, mid="<m1@x>"), "incollata")
    assert new_e and e != a


async def test_empty_message_is_refused(desk):
    with pytest.raises(Refused):
        await desk.ingest(await new_ws(desk), "   \n\n", "incollata")


async def test_concurrent_delivery_of_one_mail(desk):
    ws = await new_ws(desk)
    got = await asyncio.gather(*(desk.ingest(ws, mail(CLEAR, mid="<same@x>"), "incollata") for _ in range(6)))
    assert len({g[0] for g in got}) == 1 and sum(g[1] for g in got) == 1


async def test_stored_only_then_started(desk):
    ws = await new_ws(desk)
    run_id, _ = await desk.ingest(ws, mail(CLEAR), "demo", process=False)
    await desk.drain()
    assert (await get(desk, ws, run_id))["status"] == "ricevuto"
    await desk.process(ws, run_id, "P")
    await desk.drain()
    assert (await get(desk, ws, run_id))["status"] == "da_approvare"
    with pytest.raises(Refused):
        await desk.process(ws, run_id, "P")


# decisions -----------------------------------------------------------------------------------------------------------
async def test_approve_writes_one_numbered_quote(desk):
    ws, run_id, r = await ready(desk)
    r = await act(desk, ws, run_id, "approva")
    assert r["status"] == "inviato" and r["view"]["result"]["number"] == "PRV-2026-0001"
    out = await rows(desk, "SELECT * FROM outbox WHERE run_id = %s", run_id)
    assert len(out) == 1 and out[0]["approved_by"] == "Prova" and out[0]["recipient"] == "giulia.rossetto@officine-brenta.example"
    assert (
        out[0]["quote"]["hash"]
        == (await rows(desk, "SELECT quote_hash FROM approval WHERE run_id = %s", run_id))[0]["quote_hash"]
    )
    with pytest.raises(Refused):
        await desk.decide(ws, run_id, decision(r, "approva"))
    run2, _ = await desk.ingest(ws, mail(CLEAR + "Grazie\n"), "incollata")
    await desk.drain()
    assert (await act(desk, ws, run2, "approva"))["view"]["result"]["number"] == "PRV-2026-0002"


async def test_open_lines_stale_draft_wrong_state_are_refused(desk):
    ws, run_id, r = await ready(desk, OPEN)
    with pytest.raises(Refused, match="da decidere"):
        await desk.decide(ws, run_id, decision(r, "approva"))
    with pytest.raises(Refused, match="stato"):
        await desk.decide(ws, run_id, decision(r, "risposta", text="x"))
    with pytest.raises(Refused, match="cambiata"):
        await desk.decide(ws, run_id, {**decision(r, "rifiuta"), "quote_hash": "0"})
    with pytest.raises(Refused, match="catalogo"):
        await desk.decide(ws, run_id, decision(r, "correggi", edits=[{"n": 2, "sku": "NON-ESISTE"}]))
    with pytest.raises(Refused, match="catalogo"):
        await desk.decide(ws, run_id, decision(r, "correggi", edits=[{"n": 2, "sku": "CUS-6201-OP"}]))
    with pytest.raises(Refused, match="inesistente"):
        await desk.decide("main", run_id, decision(r, "rifiuta"))
    assert await rows(desk, "SELECT 1 FROM approval WHERE run_id = %s", run_id) == []


async def test_double_click_is_one_decision(desk):
    ws, run_id, r = await ready(desk)
    got = await asyncio.gather(*(desk.decide(ws, run_id, decision(r, "approva")) for _ in range(5)), return_exceptions=True)
    assert sum(g is None for g in got) == 1 and all(isinstance(g, Refused) for g in got if g is not None)
    await desk.drain()
    assert len(await rows(desk, "SELECT 1 FROM outbox WHERE run_id = %s", run_id)) == 1


async def test_manager_rule(desk):
    ws, run_id, r = await ready(desk, "Preventivo per 5 chiavi combinate da 13", sender="x@nuovo.example")
    with pytest.raises(Refused, match="responsabile"):
        await desk.decide(ws, run_id, decision(r, "approva"))
    assert (await act(desk, ws, run_id, "approva", "responsabile"))["status"] == "inviato"


async def test_reject(desk):
    ws, run_id, _ = await ready(desk)
    assert (await act(desk, ws, run_id, "rifiuta"))["status"] == "rifiutato"
    assert await rows(desk, "SELECT 1 FROM outbox WHERE run_id = %s", run_id) == []


async def test_question_and_answer_by_reply_mail(desk):
    ws, run_id, _ = await ready(desk, OPEN)
    r = await act(desk, ws, run_id, "chiedi")
    assert r["status"] == "attesa_cliente"
    out = (await rows(desk, "SELECT id FROM outbox WHERE run_id = %s", run_id))[0]["id"]
    reply = mail("zincate, grazie", subject="Re: Chiarimento").replace("\n\n", f"\nIn-Reply-To: <{out}@forniture>\n\n", 1)
    same, new = await desk.ingest(ws, reply, "incollata")
    assert (same, new) == (run_id, False)
    await desk.drain()
    r = await get(desk, ws, run_id)
    assert r["status"] == "da_approvare" and r["view"]["matches"]["2"]["sku"] == "RON-08-Z"
    with pytest.raises(Refused):
        await desk.decide(ws, run_id, {"action": "risposta", "text": "x", "actor": "c"})


async def test_answer_from_somebody_else_or_too_late_is_a_new_request(desk):
    ws, run_id, _ = await ready(desk, OPEN)
    await act(desk, ws, run_id, "chiedi")
    out = (await rows(desk, "SELECT id FROM outbox WHERE run_id = %s", run_id))[0]["id"]

    def reply(text, sender):
        return mail(text, sender=sender, subject="R: Chiarimento").replace("\n\n", f"\nIn-Reply-To: <{out}@x>\n\n", 1)

    other, new = await desk.ingest(ws, reply("preventivo: zincate", "x@altrove.example"), "incollata")
    assert new and other != run_id and (await get(desk, ws, run_id))["status"] == "attesa_cliente"
    colleague, new = await desk.ingest(ws, reply("zincate", "marco@officine-brenta.example"), "incollata")
    assert new and colleague != run_id  # the same domain is not the person we asked
    who = "giulia.rossetto@officine-brenta.example"
    assert (await desk.ingest(ws, reply("zincate", who), "incollata")) == (run_id, False)
    await desk.drain()
    assert (await desk.ingest(ws, reply("zincate", who), "incollata")) == (run_id, False)  # delivered twice
    assert (await desk.ingest(ws, reply("anzi, inox", who), "incollata")) == (run_id, False)
    await desk.drain()
    r = await get(desk, ws, run_id)
    assert r["view"]["replies"] == ["zincate"] or r["view"]["replies"][0].startswith("zincate")
    assert [x["sender"] for x in await desk.unread_replies(run_id)] == [who]  # kept, shown, not used
    late = [x["id"] for x in await desk.unread_replies(run_id)]
    with pytest.raises(Refused, match="fuori tempo"):
        await desk.decide(ws, run_id, decision(r, "approva"))
    await act(desk, ws, run_id, "approva", ack_replies=late)
    after, new = await desk.ingest(ws, reply("ancora una cosa: 5 preventivi", who), "incollata")
    assert new and after != run_id  # once the quote is out, a message of its own


async def test_empty_answer_is_refused_and_waiting_can_be_closed(desk):
    ws, run_id, _ = await ready(desk, OPEN)
    await act(desk, ws, run_id, "chiedi")
    with pytest.raises(Refused, match="vuota"):
        await desk.decide(ws, run_id, {"action": "risposta", "text": " ", "actor": "c", "role": "cliente"})
    await desk.decide(ws, run_id, {"action": "chiudi", "actor": "P", "page": (await get(desk, ws, run_id))["page"]})
    await desk.drain()
    assert (await get(desk, ws, run_id))["status"] == "rifiutato"


async def test_reply_to_something_else_is_a_new_request(desk):
    ws = await new_ws(desk)
    _, new = await desk.ingest(ws, mail(CLEAR).replace("\n\n", "\nIn-Reply-To: <sconosciuto@x>\n\n", 1), "incollata")
    assert new


# the outbox guard ----------------------------------------------------------------------------------------------------
async def test_nothing_goes_out_without_the_recorded_approval(desk):
    ws, run_id, r = await ready(desk)
    state = {**r["view"], "run_id": run_id, "workspace": ws, "today": "2026-11-24", "mail": r["parsed"]}
    with pytest.raises(ToolDenied, match="approvazione"):
        await desk._write_outbox(state, "preventivo", "x@y.example", "s", "b", r["view"]["quote"], "h")
    # an approval of another draft, or of another action, does not count
    async with desk.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO approval (run_id, interrupt_id, quote_hash, action, actor, role) VALUES (%s, 'i1', 'altra', 'approva', 'P', 'operatore')",
            (run_id,),
        )
        await conn.execute(
            "INSERT INTO approval (run_id, interrupt_id, quote_hash, action, actor, role) VALUES (%s, 'i2', %s, 'chiedi', 'P', 'operatore')",
            (run_id, r["view"]["quote"]["hash"]),
        )
    with pytest.raises(ToolDenied):
        await desk._write_outbox(state, "preventivo", "x@y.example", "s", "b", r["view"]["quote"], "h")
    # and an operator's approval is not enough where a manager is needed
    async with desk.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO approval (run_id, interrupt_id, quote_hash, action, actor, role) VALUES (%s, 'i3', %s, 'approva', 'P', 'operatore')",
            (run_id, r["view"]["quote"]["hash"]),
        )
    q = {**r["view"]["quote"], "totals": {**r["view"]["quote"]["totals"], "needs_manager": True}}
    with pytest.raises(ToolDenied, match="responsabile"):
        await desk._write_outbox({**state, "quote": q}, "preventivo", "x@y.example", "s", "b", q, "h")
    first = await desk._write_outbox(state, "preventivo", "x@y.example", "s", "b", r["view"]["quote"], "h")
    again = await desk._write_outbox(state, "preventivo", "x@y.example", "s", "b", r["view"]["quote"], "h")
    assert first == again and len(await rows(desk, "SELECT 1 FROM outbox WHERE run_id = %s", run_id)) == 1


# memory --------------------------------------------------------------------------------------------------------------
async def test_rule_life(desk):
    ws, run_id, _ = await ready(desk, "Preventivo per 400 rondelle piane M8")
    await act(desk, ws, run_id, "correggi", edits=[{"n": 1, "sku": "RON-08-Z"}])
    rule = (await rows(desk, "SELECT * FROM memory_rule WHERE workspace = %s", ws))[0]
    assert (rule["kind"], rule["key"], rule["value"], rule["status"]) == ("default", "mat", "zincato", "proposta")

    async def fresh(n):
        rid, _ = await desk.ingest(ws, mail(f"Preventivo per {n} rondelle piane M8"), "incollata")
        await desk.drain()
        return (await get(desk, ws, rid))["view"]["matches"]["1"]

    assert (await fresh(401))["status"] == "ambiguous"  # a proposal is not a rule
    with pytest.raises(Refused, match="responsabile"):
        await desk.decide_rule(ws, rule["id"], "approva", "P", "operatore")
    with pytest.raises(Refused):
        await desk.decide_rule("main", rule["id"], "approva", "P", "responsabile")
    with pytest.raises(Refused):
        await desk.decide_rule(ws, rule["id"], "boh", "P", "responsabile")
    await desk.decide_rule(ws, rule["id"], "approva", "P", "responsabile")
    m = await fresh(402)
    assert (m["sku"], m["how"]) == ("RON-08-Z", "memory")
    with pytest.raises(Refused, match="già"):
        await desk.decide_rule(ws, rule["id"], "approva", "P", "responsabile")
    await desk.decide_rule(ws, rule["id"], "revoca", "P", "responsabile")
    assert (await fresh(403))["status"] == "ambiguous"


async def test_contradicting_rule_is_refused(desk):
    ws = await new_ws(desk)
    async with desk.pool.connection() as conn:
        for v, s in (("zincato", "approvata"), ("inox A2", "proposta")):
            await conn.execute(
                "INSERT INTO memory_rule (workspace, customer_id, kind, key, value, family, status, proposed_by) VALUES (%s, 'C001', 'default', 'mat', %s, 'dado', %s, 'P')",
                (ws, v, s),
            )
    bad = (await rows(desk, "SELECT id FROM memory_rule WHERE workspace = %s AND status = 'proposta'", ws))[0]["id"]
    with pytest.raises(Refused, match="contraddizione"):
        await desk.decide_rule(ws, bad, "approva", "P", "responsabile")
    await desk.decide_rule(ws, bad, "respingi", "P", "responsabile")


# audit ---------------------------------------------------------------------------------------------------------------
async def test_audit_chain_detects_every_tampering(desk):
    ws, run_id, _ = await ready(desk)
    await act(desk, ws, run_id, "approva")
    async with desk.pool.connection() as conn:
        assert (await db.verify_audit(conn, ws))[:2] == (True, 4)
        for sql in ("UPDATE audit SET actor = 'x' WHERE workspace = %s", "DELETE FROM audit WHERE workspace = %s"):
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                await conn.execute(sql, (ws,))
        with pytest.raises(psycopg.errors.RaiseException):
            await conn.execute("TRUNCATE audit")
        with pytest.raises(psycopg.errors.RaiseException):  # naming another workspace does not open this one
            async with conn.transaction():
                await conn.execute("SELECT set_config('quotedesk.purge', 'demo-other', true)")
                await conn.execute("DELETE FROM audit WHERE workspace = %s", (ws,))
        # somebody with full rights on the database disables the trigger: the chain still shows it
        for sql, why in (
            ("UPDATE audit SET actor = 'x' WHERE workspace = %s AND seq = 2", "modificata"),
            ('UPDATE audit SET data = \'{"totale": "1"}\' WHERE workspace = %s AND seq = 4', "modificata"),
            ("UPDATE audit SET subject = 'r-altro' WHERE workspace = %s AND seq = 2", "modificata"),
            ("UPDATE audit SET action = 'x' WHERE workspace = %s AND seq = 2", "modificata"),
            ("UPDATE audit SET prev_hash = repeat('0', 64) WHERE workspace = %s AND seq = 3", "non segue"),
            ("DELETE FROM audit WHERE workspace = %s AND seq = 2", "manca"),
        ):
            async with conn.transaction(force_rollback=True):
                await conn.execute("ALTER TABLE audit DISABLE TRIGGER audit_guard")
                await conn.execute(sql, (ws,))
                ok, _, text = await db.verify_audit(conn, ws)
                assert not ok and why in text
        assert (await db.verify_audit(conn, ws))[0]


async def test_audit_never_forks_under_concurrency(desk):
    ws = await new_ws(desk)

    async def one(i):
        async with desk.pool.connection() as conn, conn.transaction():
            await db.audit(conn, ws, "P", "prova", str(i), {"i": i})

    await asyncio.gather(*(one(i) for i in range(20)))
    async with desk.pool.connection() as conn:
        assert (await db.verify_audit(conn, ws))[:2] == (True, 21)


# leases and recovery inside one process ------------------------------------------------------------------------------
async def test_a_run_is_claimed_once(desk, pool, cat):
    ws = await new_ws(desk)
    await desk.ingest(ws, mail(CLEAR), "incollata")
    other = Desk(pool, cat, settings())
    got = await asyncio.gather(desk.claim(), other.claim())
    assert sum(g is not None for g in got) == 1
    mine = next(g for g in got if g)
    owner = desk if got[0] else other
    await owner.execute(mine)


async def test_expired_lease_is_taken_over_and_the_old_owner_cannot_write(desk, pool, cat):
    ws = await new_ws(desk)
    run_id, _ = await desk.ingest(ws, mail(CLEAR), "incollata")
    row = await desk.claim()
    assert row["id"] == run_id
    other = Desk(pool, cat, settings())
    assert await other.claim() is None
    async with pool.connection() as conn:
        await conn.execute("UPDATE run SET lease_until = now() - interval '1 second' WHERE id = %s", (run_id,))
    again = await other.claim()
    assert again["id"] == run_id and again["recovered"] == 1
    await desk._fail(run_id, ws, "vecchio proprietario")
    assert (await get(desk, ws, run_id))["status"] == "in_corso"
    await other.execute(again)
    assert (await get(desk, ws, run_id))["status"] == "da_approvare"


async def test_heartbeat_keeps_the_lease_and_stops_work_that_lost_it(desk):
    d = Desk(desk.pool, desk.cat, settings(lease_seconds=0.3))
    ws = await new_ws(desk)
    run_id, _ = await desk.ingest(ws, mail(CLEAR), "incollata")
    row = await d.claim()
    work = asyncio.create_task(asyncio.sleep(30))
    beat = asyncio.create_task(d._heartbeat(run_id, work))
    await asyncio.sleep(0.7)
    assert await desk.claim() is None  # still held after two lease times
    async with desk.pool.connection() as conn:
        await conn.execute("UPDATE run SET lease_owner = 'altro' WHERE id = %s", (run_id,))
    await asyncio.wait([work], timeout=2)
    assert work.cancelled()
    await beat
    assert row


async def test_failure_is_visible_and_can_be_retried(desk, monkeypatch):
    ws = await new_ws(desk)
    run_id, _ = await desk.ingest(ws, mail(CLEAR), "incollata")
    real = desk.matcher.match

    async def broken(*a, **kw):
        raise RuntimeError("guasto")

    monkeypatch.setattr(desk.matcher, "match", broken)
    await desk.drain()
    r = await get(desk, ws, run_id)
    assert r["status"] == "errore" and "guasto" in r["error"]
    monkeypatch.setattr(desk.matcher, "match", real)
    await desk.process(ws, run_id, "P")
    await desk.drain()
    assert (await get(desk, ws, run_id))["status"] == "da_approvare"
    reads = await rows(desk, "SELECT 1 FROM run_event WHERE run_id = %s AND node = 'leggi_regole' AND type = 'fine'", run_id)
    assert len(reads) == 1  # resumed from the checkpoint after the reader, not from the start


async def test_endless_failure_stops(desk):
    ws = await new_ws(desk)
    run_id, _ = await desk.ingest(ws, mail(CLEAR), "incollata")
    async with desk.pool.connection() as conn:
        await conn.execute("UPDATE run SET attempts = 99 WHERE id = %s", (run_id,))
    await desk.drain()
    assert "troppi tentativi" in (await get(desk, ws, run_id))["error"]


async def test_decision_survives_a_crash_before_the_graph_saw_it(desk, pool, cat):
    ws, run_id, r = await ready(desk)
    await desk.decide(ws, run_id, decision(r, "approva"))  # recorded; the process dies here
    other = Desk(pool, cat, settings())
    await other.drain()
    assert (await get(desk, ws, run_id))["status"] == "inviato"


async def test_old_decision_is_not_applied_to_a_new_question(desk, pool):
    """Crash after the graph acted on a correction but before `pending` was cleared: the next interrupt is a new one."""
    ws, run_id, r = await ready(desk, OPEN)
    stale = r["interrupt_id"]
    d = decision(r, "correggi", edits=[{"n": 2, "sku": "RON-08-Z"}])
    await desk.decide(ws, run_id, d)
    await desk.drain()
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE run SET status = 'in_coda', pending = %s WHERE id = %s",
            (Jsonb({"interrupt_id": stale, "decision": {**d, "action": "rifiuta"}}), run_id),
        )
    await desk.drain()
    r2 = await get(desk, ws, run_id)
    assert r2["status"] == "da_approvare" and r2["interrupt_id"] != stale


async def test_an_answer_is_applied_to_its_own_question_only(desk, pool):
    """The customer's answer carries no draft hash, so only the interrupt it was given for protects the next question."""
    ws, run_id, _ = await ready(desk, OPEN)
    first = await act(desk, ws, run_id, "chiedi")
    answer = {"action": "risposta", "text": "non saprei", "actor": "cliente", "role": "cliente"}
    await desk.decide(ws, run_id, answer)
    await desk.drain()
    await act(desk, ws, run_id, "chiedi")
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE run SET status = 'in_coda', pending = %s WHERE id = %s",
            (Jsonb({"interrupt_id": first["interrupt_id"], "decision": {**answer, "text": "zincate"}}), run_id),
        )
    await desk.drain()
    r = await get(desk, ws, run_id)
    assert r["status"] == "attesa_cliente" and r["view"]["replies"] == ["non saprei"]


async def test_background_worker(desk):
    await desk.start()
    ws = await new_ws(desk)
    run_id, _ = await desk.ingest(ws, mail(CLEAR), "incollata")
    assert await desk.wait(run_id, 15) == "da_approvare"


async def test_worker_survives_errors(desk, monkeypatch):
    calls = 0

    async def flaky():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise psycopg.OperationalError("giù")
        return None

    monkeypatch.setattr(desk, "claim", flaky)
    await desk.start()
    await asyncio.sleep(1.4)
    assert calls >= 2


# workspaces ----------------------------------------------------------------------------------------------------------
async def test_purge_removes_everything_of_an_expired_demo_only(desk):
    ws, run_id, _ = await ready(desk)
    keep, _, _ = await ready(desk)
    async with desk.pool.connection() as conn:
        await conn.execute("UPDATE workspace SET last_seen = now() - interval '2 days' WHERE id = %s", (ws,))
    assert await desk.purge_demo() >= 1
    for table in ("email", "run", "audit"):
        assert await rows(desk, f"SELECT 1 FROM {table} WHERE workspace = %s", ws) == []
        assert await rows(desk, f"SELECT 1 FROM {table} WHERE workspace = %s", keep) != []
    assert await rows(desk, "SELECT 1 FROM checkpoints WHERE thread_id = %s", run_id) == []


async def test_seeded_demo_has_no_empty_screen(desk):
    ws = await new_ws(desk)
    await desk.start()
    await demo.seed(desk, ws)
    status = {
        r["subject"]: r["status"]
        for r in await rows(
            desk, "SELECT e.subject, r.status FROM run r JOIN email e ON e.id = r.email_id WHERE r.workspace = %s", ws
        )
    }
    assert len(status) == len(demo.SAMPLES) and "errore" not in status.values()
    assert (
        status["Richiesta offerta viteria e varie"] == "inviato"
        and status["Conferma ordine 4471"] == "chiuso"
        and status["preventivo bulloneria"] == "ricevuto"
    )
    assert len(await rows(desk, "SELECT 1 FROM memory_rule WHERE workspace = %s", ws)) == 1
    await demo.seed(desk, ws)  # idempotent
    assert len(await rows(desk, "SELECT 1 FROM outbox WHERE workspace = %s", ws)) == 1


async def test_migrate_twice_writes_vectors_once(pool, cat):
    assert await db.migrate(pool, cat) == {"vectors": 0}


async def test_checkpoints_hold_plain_data_only(desk):
    _, run_id, _ = await ready(desk)
    snap = await desk.graph.aget_state({"configurable": {"thread_id": run_id}})

    def plain(x):
        if isinstance(x, dict):
            return all(isinstance(k, str) and plain(v) for k, v in x.items())
        if isinstance(x, list):
            return all(plain(v) for v in x)
        return x is None or isinstance(x, str | int | float | bool)

    assert plain(snap.values)


# accounts ------------------------------------------------------------------------------------------------------------
async def test_accounts(pool):
    async with pool.connection() as conn:
        with pytest.raises(ValueError):
            await accounts.add(conn, "a", "capo", "lunga-abbastanza")
        with pytest.raises(ValueError):
            await accounts.add(conn, "a", "operatore", "corta")
        with pytest.raises(ValueError):
            await accounts.add(conn, " ", "operatore", "lunga-abbastanza")
        await accounts.add(conn, "anna", "operatore", "lunga-abbastanza")
        assert await accounts.login(conn, "anna", "sbagliata-password") == ""
        assert await accounts.login(conn, "nessuno", "lunga-abbastanza") == ""
        token = await accounts.login(conn, "anna", "lunga-abbastanza")
        assert await accounts.by_token(conn, token) == {"name": "anna", "role": "operatore"}
        stored = await (await conn.execute("SELECT * FROM login")).fetchall()
        assert token not in str(stored)
        await accounts.logout(conn, token)
        assert await accounts.by_token(conn, token) is None
        token = await accounts.login(conn, "anna", "lunga-abbastanza")
        await conn.execute("UPDATE login SET expires = now() - interval '1 second'")
        assert await accounts.by_token(conn, token) is None
        token = await accounts.login(conn, "anna", "lunga-abbastanza")
        await accounts.add(conn, "anna", "responsabile", "nuova-password-1")  # a new password ends the sessions
        assert await accounts.by_token(conn, token) is None
