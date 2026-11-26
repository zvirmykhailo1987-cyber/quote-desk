# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The service around the graph: mail in (once), runs with a lease, decisions recorded before they act, the demo outbox.

A run survives its process. Every step is checkpointed in Postgres before the next one starts; a decision is written
to ``run.pending`` in the same transaction as its approval and audit entry; a run whose lease expired is taken over by
any other process and continues from its last checkpoint. Nothing here can send anything outside: the outbox is a table.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import secrets
import time
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import psycopg
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.types import Command
from psycopg import AsyncConnection
from psycopg.errors import ForeignKeyViolation, UniqueViolation
from psycopg.types.json import Jsonb

from quotedesk import mailparse
from quotedesk import memory as mem
from quotedesk.account import part_id
from quotedesk.catalogue import Catalogue
from quotedesk.db import Pool, audit, digest
from quotedesk.graph.build import Deps, LateReply, build, refuse
from quotedesk.llm import ModelReader
from quotedesk.matching import Matcher
from quotedesk.memory import Rule
from quotedesk.pricing import PricingError
from quotedesk.retrieval import BM25, Hybrid, PgVectors
from quotedesk.runtime import BudgetExceeded, Limits, NodeTimeout, StateTooNew, ToolDenied, Tracer

log = logging.getLogger("quotedesk")
STATUS_IT = {
    "ricevuto": "Da elaborare", "in_coda": "In coda", "in_corso": "In lavorazione", "da_approvare": "Da approvare", "attesa_cliente": "In attesa del cliente",
    "inviato": "Inviato", "rifiutato": "Rifiutato", "chiuso": "Chiuso", "errore": "Errore",
}  # fmt: skip
DONE = ("inviato", "rifiutato", "chiuso")
MOVING = ("in_coda", "in_corso")


class Refused(ValueError):
    """The action cannot be done; the text is for the person who asked."""


@dataclass
class Settings:
    lease_seconds: float = 30.0
    poll_seconds: float = 0.4
    max_attempts: int = 5
    concurrency: int = 4
    pace_ms: int = 0
    demo_ttl_hours: float = 6.0
    today: date | None = None  # fixed by tests and by the demo data
    limits: Limits = field(default_factory=Limits)

    @classmethod
    def from_env(cls) -> Settings:
        e = os.environ
        return cls(
            lease_seconds=float(e.get("QUOTEDESK_LEASE_SECONDS", "30")),
            pace_ms=int(e.get("QUOTEDESK_PACE_MS", "0")),
            demo_ttl_hours=float(e.get("QUOTEDESK_DEMO_TTL_HOURS", "6")),
            today=date.fromisoformat(e["QUOTEDESK_TODAY"]) if e.get("QUOTEDESK_TODAY") else None,
        )


def new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(8)}"


class Desk:
    def __init__(
        self,
        pool: Pool,
        catalogue: Catalogue,
        settings: Settings | None = None,
        *,
        matcher: Matcher | None = None,
        model: ModelReader | None = None,
        reader: Any = None,
    ) -> None:
        self.pool, self.cat, self.settings = pool, catalogue, settings or Settings()
        limits = self.settings.limits
        self.hybrid = Hybrid(PgVectors(pool), BM25(catalogue.items), timeout=limits.search_seconds)
        self.matcher = matcher or Matcher(catalogue, self.hybrid)
        self.tracer = Tracer(pool, self.settings.pace_ms)
        extra = {"reader": reader} if reader is not None else {}
        self.deps = Deps(
            catalogue,
            self.matcher,
            self.tracer,
            limits,
            model=model,
            today=self.today,
            find_sent=self._find_sent,
            load_rules=self.approved_rules,
            propose_rule=self._propose,
            write_outbox=self._write_outbox,
            **extra,
        )
        # only plain data is ever stored in a checkpoint, so nothing else may be rebuilt from one
        self.saver = AsyncPostgresSaver(pool, serde=JsonPlusSerializer(allowed_msgpack_modules=None))
        self.graph = build(self.deps).compile(checkpointer=self.saver)
        self.owner = new_id("p")
        self.wake = asyncio.Event()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._stop = False

    def today(self) -> date:
        return self.settings.today or date.today()

    # --- lifecycle ----------------------------------------------------------------------------------------------------
    async def start(self) -> None:
        self._stop = False
        self._spawn(self._loop())

    async def stop(self) -> None:
        self._stop = True
        self.wake.set()
        for t in list(self._tasks):
            t.cancel()
        for t in list(self._tasks):
            with suppress(asyncio.CancelledError, Exception):
                await t
        self._tasks.clear()

    def _spawn(self, coro: Any) -> asyncio.Task[Any]:
        t = asyncio.create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        return t

    async def _loop(self) -> None:
        running: set[asyncio.Task[Any]] = set()
        last_purge = 0.0
        while not self._stop:
            try:
                running = {t for t in running if not t.done()}
                if len(running) < self.settings.concurrency and (row := await self.claim()):
                    running.add(self._spawn(self._guarded(row)))
                    continue
                if time.monotonic() - last_purge > 300:
                    last_purge = time.monotonic()
                    await self.purge_demo()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # the database may be away for a while: keep trying
                log.warning("worker: %s", exc)
                await asyncio.sleep(1)
            with suppress(TimeoutError):
                await asyncio.wait_for(self.wake.wait(), self.settings.poll_seconds)
            self.wake.clear()

    async def claim(self) -> dict[str, Any] | None:
        """Take one run: queued, or left behind by a process that stopped renewing its lease."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """UPDATE run SET lease_owner = %s, lease_until = now() + make_interval(secs => %s), attempts = attempts + 1,
                     recovered = recovered + (status = 'in_corso')::int, status = 'in_corso', updated_at = now()
                   WHERE id = (SELECT id FROM run WHERE status = 'in_coda' OR (status = 'in_corso' AND lease_until < now())
                               ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING *""",
                (self.owner, self.settings.lease_seconds),
            )
            return await cur.fetchone()

    async def _guarded(self, row: dict[str, Any]) -> None:
        work = asyncio.create_task(self.execute(row))
        beat = asyncio.create_task(self._heartbeat(row["id"], work))
        try:
            await work
        except asyncio.CancelledError:
            work.cancel()
            raise
        except Exception as exc:
            log.warning("run %s: %s", row["id"], exc)
        finally:
            beat.cancel()

    async def _heartbeat(self, run_id: str, work: asyncio.Task[Any]) -> None:
        while not work.done():
            await asyncio.sleep(self.settings.lease_seconds / 3)
            try:
                async with self.pool.connection() as conn:
                    cur = await conn.execute(
                        "UPDATE run SET lease_until = now() + make_interval(secs => %s) WHERE id = %s AND lease_owner = %s AND status = 'in_corso'",
                        (self.settings.lease_seconds, run_id, self.owner),
                    )
                if cur.rowcount == 0 and not work.done():
                    work.cancel()  # somebody else took the run over
                    return
            except Exception as exc:
                log.warning("lease %s: %s", run_id, exc)

    # --- one run ------------------------------------------------------------------------------------------------------
    async def execute(self, row: dict[str, Any]) -> None:
        run_id = row["id"]
        config: Any = {"configurable": {"thread_id": run_id}, "recursion_limit": 80}
        try:
            if row["attempts"] > self.settings.max_attempts:
                raise RuntimeError("troppi tentativi")
            snap = await self.graph.aget_state(config)
            pending = row["pending"]
            waiting = {i.id for i in snap.interrupts}
            if not snap.values:
                await self.graph.ainvoke(await self._initial(row), config, durability="sync")
            elif pending and pending["interrupt_id"] in waiting:
                await self.graph.ainvoke(
                    Command(resume={pending["interrupt_id"]: pending["decision"]}), config, durability="sync"
                )
            elif snap.next and not waiting:
                await self.graph.ainvoke(None, config, durability="sync")
            await self._settle(run_id, config)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            with suppress(ForeignKeyViolation):  # the workspace was deleted meanwhile
                await self._fail(run_id, row["workspace"], explain(exc))
            raise
        finally:
            await self._forget_if_gone(run_id)

    async def _initial(self, row: dict[str, Any]) -> dict[str, Any]:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM email WHERE id = %s", (row["email_id"],))
            mail = await cur.fetchone()
        assert mail is not None
        return {
            "run_id": row["id"], "workspace": row["workspace"], "today": self.today().isoformat(), "mail": mail["parsed"], "customer_id": mail["customer_id"],
            "spent": {}, "force": bool((row["view"] or {}).get("force")),
        }  # fmt: skip

    async def _settle(self, run_id: str, config: Any) -> None:
        snap = await self.graph.aget_state(config)
        v = snap.values
        view = {
            k: v.get(k)
            for k in (
                "reading",
                "matches",
                "quote",
                "customer_id",
                "question",
                "replies",
                "outcome",
                "result",
                "revisions",
                "spent",
                "overrides",
                "confirmed",
                "kind_ok",
            )
        }
        status, interrupt_id = "errore", None
        if snap.interrupts:
            status = "da_approvare" if snap.interrupts[0].value["type"] == "approvazione" else "attesa_cliente"
            interrupt_id = snap.interrupts[0].id
            why = (v.get("decision") or {}).get("why") if (v.get("decision") or {}).get("action") == "ripeti" else None
            view["refused"] = why or (
                (v.get("decision") or {}).get("why") if (v.get("decision") or {}).get("action") == "ricalcola" else None
            )
        elif not snap.next:
            status = v.get("outcome") or "errore"
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(
                """UPDATE run SET status = %s, interrupt_id = %s, pending = NULL, view = %s, lease_owner = NULL, lease_until = NULL, error = NULL, attempts = 0,
                   updated_at = now() WHERE id = %s AND lease_owner = %s""",
                (status, interrupt_id, Jsonb(view), run_id, self.owner),
            )
            await conn.execute(
                "INSERT INTO run_event (run_id, graph, node, type, data) VALUES (%s, 'preventivo', 'stato', 'stato', %s)",
                (run_id, Jsonb({"stato": status})),
            )

    async def _fail(self, run_id: str, workspace: str, error: str) -> None:
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(
                "UPDATE run SET status = 'errore', error = %s, lease_owner = NULL, lease_until = NULL, updated_at = now() WHERE id = %s AND lease_owner = %s",
                (error, run_id, self.owner),
            )
            await conn.execute(
                "INSERT INTO run_event (run_id, graph, node, type, data) VALUES (%s, 'preventivo', 'stato', 'stato', %s)",
                (run_id, Jsonb({"stato": "errore"})),
            )
            await audit(conn, workspace, "sistema", "lavorazione.errore", run_id, {"errore": error})

    # --- in -----------------------------------------------------------------------------------------------------------
    async def ingest(
        self,
        workspace: str,
        raw: str | bytes,
        source: str,
        *,
        actor: str = "sistema",
        customer_id: str | None = None,
        process: bool = True,
    ) -> tuple[str, bool]:
        """(run id, whether it is new). The same message twice is one run: the key is its Message-ID, else its content."""
        mail = await asyncio.to_thread(mailparse.parse, raw, received=self.today().isoformat())
        if not any(x.text.strip() for x in mail.lines):
            raise Refused("Il messaggio è vuoto.")
        identity = digest([mail.message_id, mail.sender, mail.subject, "" if mail.message_id else mail.date, mail.fingerprint])
        # an answer to a question of ours continues the run that asked it, if it comes from whom we asked and we still wait for it
        parent = await self._asked_by(workspace, mail.in_reply_to, mail.sender) if mail.in_reply_to else None
        if parent and await self._reply(workspace, parent, mail, identity):
            return parent["id"], False
        key = "mail:" + hashlib.sha256(identity.encode()).hexdigest()
        if not customer_id:
            c = self.cat.by_domain.get(mail.domain)
            customer_id = c.id if c else None
        email_id, run_id = new_id("m"), new_id("r")
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                """INSERT INTO email (id, workspace, key, source, sender, subject, sent_on, customer_id, parsed) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (workspace, key) DO NOTHING""",
                (
                    email_id,
                    workspace,
                    key,
                    source,
                    mail.sender,
                    mail.subject or "(senza oggetto)",
                    mail.date[:10],
                    customer_id,
                    Jsonb(mail.as_dict()),
                ),
            )
            if cur.rowcount == 0:
                cur = await conn.execute(
                    "SELECT r.id FROM run r JOIN email e ON e.id = r.email_id WHERE e.workspace = %s AND e.key = %s",
                    (workspace, key),
                )
                row = await cur.fetchone()
                assert row is not None
                return str(row["id"]), False
            await conn.execute(
                "INSERT INTO run (id, workspace, email_id, status) VALUES (%s, %s, %s, %s)",
                (run_id, workspace, email_id, "in_coda" if process else "ricevuto"),
            )
            await audit(
                conn,
                workspace,
                actor,
                "messaggio.ricevuto",
                run_id,
                {"da": mail.sender, "oggetto": mail.subject[:120], "fonte": source},
            )
        if process:
            self.wake.set()
        return run_id, True

    async def process(self, workspace: str, run_id: str, actor: str) -> None:
        """Start a message that was only stored, or retry one that failed, from its last checkpoint."""
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "UPDATE run SET status = 'in_coda', error = NULL, attempts = 0, updated_at = now() WHERE id = %s AND workspace = %s AND status IN ('errore', 'ricevuto') RETURNING status",
                (run_id, workspace),
            )
            if await cur.fetchone() is None:
                raise Refused("Questo messaggio è già stato elaborato.")
            await audit(conn, workspace, actor, "lavorazione.avviata", run_id)
        self.wake.set()

    async def reopen(self, workspace: str, run_id: str, actor: str) -> None:
        """A person says that a message closed as 'not a request' is one: the run starts again and may not close by itself."""
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "UPDATE run SET status = 'in_coda', pending = NULL, interrupt_id = NULL, attempts = 0, view = %s, updated_at = now() WHERE id = %s AND workspace = %s AND status = 'chiuso' RETURNING id",
                (Jsonb({"force": True}), run_id, workspace),
            )
            if await cur.fetchone() is None:
                raise Refused("Solo un messaggio chiuso si può riaprire.")
            await audit(conn, workspace, actor, "lavorazione.riaperta", run_id)
            # inside the transaction the run cannot be claimed yet, so nobody sees the old checkpoints
            await self.saver.adelete_thread(run_id)
        self.wake.set()

    async def _asked_by(self, workspace: str, message_id: str, sender: str) -> dict[str, Any] | None:
        """The run whose question this answers. Only the address we asked may answer: at a public provider, or in a big company, the
        same domain is anybody."""
        key = message_id.strip("<> ").partition("@")[0]
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT r.id, r.status, r.view, o.id AS question FROM outbox o JOIN run r ON r.id = o.run_id WHERE o.id = %s AND o.workspace = %s AND o.kind = 'domanda' "
                "AND r.workspace = %s AND lower(o.recipient) = lower(%s)",
                (key, workspace, workspace, sender),
            )
            return await cur.fetchone()

    async def _reply(self, workspace: str, parent: dict[str, Any], mail: mailparse.Mail, identity: str) -> bool:
        """Keep the answer, once, and hand it to the graph if it answers the question that is open now; otherwise a person reads it.
        One transaction under the lock of the run: after a crash nothing is stored and the mail is delivered again, and whoever decides
        at the same moment either sees this answer or has been seen by it."""
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute("SELECT * FROM run WHERE id = %s AND workspace = %s FOR UPDATE", (parent["id"], workspace))
            row = await cur.fetchone()
            if row is None or row["status"] in ("inviato", "rifiutato", "chiuso"):
                return False  # too late for that run: a message of its own
            current = ((row["view"] or {}).get("question") or {}).get("id")
            opened = row["status"] == "attesa_cliente" and bool(row["interrupt_id"]) and parent["question"] == current
            cur = await conn.execute(
                "INSERT INTO reply (id, workspace, run_id, key, question, sender, parsed, used) VALUES (%s, %s, %s, %s, %s, %s, %s, false) ON CONFLICT (workspace, key) DO NOTHING RETURNING id",
                (new_id("a"), workspace, parent["id"], identity, parent["question"], mail.sender, Jsonb(mail.as_dict())),
            )
            kept = await cur.fetchone()
            if kept is None:
                return True  # delivered twice
            if opened:
                answer = {
                    "action": "risposta",
                    "text": "\n".join(x.text for x in mail.lines) or "(vuota)",
                    "mail": mail.as_dict(),
                    "actor": mail.sender,
                    "role": "cliente",
                }
                await self._record(conn, row, answer)
                await conn.execute("UPDATE reply SET used = true WHERE id = %s", (kept["id"],))
            else:
                await audit(conn, workspace, mail.sender, "risposta.fuori_tempo", parent["id"], {"domanda": parent["question"]})
        self.wake.set()
        return True

    async def unread_replies(self, run_id: str) -> list[dict[str, Any]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT id, sender, parsed, at FROM reply WHERE run_id = %s AND NOT used ORDER BY at", (run_id,)
            )
            return await cur.fetchall()

    # --- decisions ----------------------------------------------------------------------------------------------------
    async def decide(self, workspace: str, run_id: str, decision: dict[str, Any]) -> None:
        try:
            await self._decide(workspace, run_id, decision)
        except UniqueViolation as exc:
            raise Refused("La decisione era già stata presa.") from exc
        self.wake.set()

    async def _decide(self, workspace: str, run_id: str, decision: dict[str, Any]) -> None:
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute("SELECT * FROM run WHERE id = %s AND workspace = %s FOR UPDATE", (run_id, workspace))
            row = await cur.fetchone()
            if row is None:
                raise Refused("Lavorazione inesistente.")
            await self._record(conn, row, decision)
        self.wake.set()

    async def _record(self, conn: AsyncConnection[Any], row: dict[str, Any], decision: dict[str, Any]) -> None:
        """Record a decision once, then let the graph act on it. Refused when stale, incomplete or above the person's role. The caller
        holds the lock of the run."""
        run_id, workspace = row["id"], row["workspace"]
        action = decision.get("action")
        waiting_customer = row["status"] == "attesa_cliente"
        if row["status"] not in ("da_approvare", "attesa_cliente") or not row["interrupt_id"]:
            raise Refused("Questa lavorazione non aspetta una decisione.")
        if waiting_customer != (action in ("risposta", "chiudi")):
            raise Refused("Azione non prevista in questo stato.")
        cur = await conn.execute("SELECT id FROM reply WHERE run_id = %s AND NOT used ORDER BY id", (run_id,))
        late = [r["id"] for r in await cur.fetchall()]
        if decision.get("role") != "cliente" and decision.get("page") != page_of(row, late):
            raise Refused(
                "La pagina non è più quella che si vede qui: qualcosa è cambiato nel frattempo. Rileggere e decidere di nuovo."
            )
        if waiting_customer:
            if action == "risposta" and not str(decision.get("text", "")).strip():
                raise Refused("La risposta è vuota.")
            quote_hash = "-"
        else:
            cur = await conn.execute("SELECT parsed FROM email WHERE id = %s", (row["email_id"],))
            email = await cur.fetchone()
            assert email is not None
            problem = refuse({**row["view"], "run_id": run_id, "mail": email["parsed"]}, decision, self.today().isoformat())
            if not problem and action == "approva" and set(decision.get("ack_replies") or []) != set(late):
                problem = "c'è una risposta del cliente arrivata fuori tempo: confermare di averla letta"
            if problem:
                raise Refused(problem[0].upper() + problem[1:] + ".")
            for e in decision.get("edits", []):
                if e.get("sku"):
                    item = self.cat.by_sku.get(e["sku"])
                    if item is None or not item.active:
                        raise Refused(f"Il codice {str(e['sku'])[:30]} non è un articolo attivo del catalogo.")
            quote_hash = str(decision["quote_hash"])
        clean = {
            k: decision[k]
            for k in (
                "action",
                "actor",
                "role",
                "quote_hash",
                "edits",
                "customer_id",
                "text",
                "subject",
                "ack_parts",
                "ack_replies",
                "mail",
                "confirm",
                "kind_ok",
            )
            if k in decision
        }
        await conn.execute(
            "INSERT INTO approval (run_id, interrupt_id, quote_hash, action, actor, role, data) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (run_id, row["interrupt_id"], quote_hash, action, decision["actor"], decision.get("role", ""), Jsonb(clean)),
        )
        await conn.execute(
            "UPDATE run SET status = 'in_coda', pending = %s, attempts = 0, updated_at = now() WHERE id = %s",
            (Jsonb({"interrupt_id": row["interrupt_id"], "decision": clean}), run_id),
        )
        log_data: dict[str, Any] = {"ruolo": decision.get("role", "")}
        if not waiting_customer:
            log_data |= {"bozza": quote_hash, "totale": row["view"]["quote"]["totals"]["total"]}
        if decision.get("edits"):
            log_data["correzioni"] = decision["edits"]
        if decision.get("ack_parts"):
            log_data["parti non lette"] = decision["ack_parts"]
        if decision.get("ack_replies"):
            log_data["risposte fuori tempo lette"] = decision["ack_replies"]
        if decision.get("confirm"):
            parts = {part_id(u): u["text"] for u in (row["view"].get("reading") or {}).get("unread", [])}
            log_data["parti confermate"] = {i: parts.get(i, "") for i in decision["confirm"]}
        if decision.get("kind_ok"):
            log_data["tipo"] = "è una richiesta di prezzo"
        if decision.get("customer_id"):
            log_data["cliente"] = decision["customer_id"]
        if action == "risposta" and decision.get("role") != "cliente":
            log_data["risposta"] = "riportata a mano"
        await audit(conn, workspace, str(decision["actor"]), f"decisione.{action}", run_id, log_data)

    async def _write_outbox(
        self,
        state: dict[str, Any],
        kind: str,
        recipient: str,
        subject: str,
        body: str,
        quote: dict[str, Any] | None,
        key: str,
    ) -> dict[str, Any]:
        """The only way out, and it stays in the database. Needs a recorded approval of exactly this draft."""
        run_id, ws = state["run_id"], state["workspace"]
        action = "approva" if kind == "preventivo" else "chiedi"
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute("SELECT pg_advisory_xact_lock(816202, hashtext(%s))", (run_id,))
            cur = await conn.execute(
                "SELECT * FROM outbox WHERE run_id = %s AND kind = %s AND content_hash = %s", (run_id, kind, key)
            )
            if done := await cur.fetchone():
                return {"id": done["id"], "number": done["number"]}
            cur = await conn.execute(
                "SELECT actor, role, data FROM approval WHERE run_id = %s AND quote_hash = %s AND action = %s",
                (run_id, state["quote"]["hash"], action),
            )
            ok = await cur.fetchone()
            if ok is None:
                raise ToolDenied("outbox.write: manca l'approvazione registrata di questa bozza")
            if kind == "preventivo" and state["quote"]["totals"]["needs_manager"] and ok["role"] != "responsabile":
                raise ToolDenied("outbox.write: serve un responsabile")
            number = None
            if kind == "preventivo":
                # the lock a customer's answer takes too: it is either already stored, and seen here, or it finds the quote sent
                await conn.execute("SELECT 1 FROM run WHERE id = %s FOR UPDATE", (run_id,))
                cur = await conn.execute("SELECT id FROM reply WHERE run_id = %s AND NOT used", (run_id,))
                if {r["id"] for r in await cur.fetchall()} - set(ok["data"].get("ack_replies") or []):
                    raise LateReply("è arrivata una risposta del cliente che nessuno ha ancora letto")
                cur = await conn.execute(
                    "INSERT INTO quote_number VALUES (%s, 1) ON CONFLICT (workspace) DO UPDATE SET last = quote_number.last + 1 RETURNING last",
                    (ws,),
                )
                n = await cur.fetchone()
                assert n is not None
                number = f"PRV-{self.today().year}-{n['last']:04d}"
                used = [r for x in (quote or {}).get("lines", []) for r in state["matches"][str(x["n"])].get("rule_ids") or []]
                if used:
                    await conn.execute("UPDATE memory_rule SET uses = uses + 1 WHERE id = ANY(%s)", (used,))
            out_id = new_id("o")
            await conn.execute(
                "INSERT INTO outbox (id, workspace, run_id, kind, recipient, subject, body, number, quote, content_hash, approved_by) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    out_id,
                    ws,
                    run_id,
                    kind,
                    recipient,
                    subject,
                    body,
                    number,
                    Jsonb({**quote, "number": number, "customer_id": state.get("customer_id"), "date": self.today().isoformat()})
                    if quote
                    else None,
                    key,
                    ok["actor"],
                ),
            )
            await audit(
                conn,
                ws,
                ok["actor"],
                f"posta.{kind}",
                run_id,
                {"a": recipient, "numero": number, "bozza": state["quote"]["hash"]},
            )
        return {"id": out_id, "number": number}

    async def _find_sent(self, run_id: str, kind: str, key: str) -> dict[str, Any] | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT id, number FROM outbox WHERE run_id = %s AND kind = %s AND content_hash = %s", (run_id, kind, key)
            )
            row = await cur.fetchone()
        return {"id": row["id"], "number": row["number"]} if row else None

    # --- memory -------------------------------------------------------------------------------------------------------
    async def approved_rules(self, workspace: str, customer_id: str) -> list[Rule]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT * FROM memory_rule WHERE workspace = %s AND customer_id = %s AND status = 'approvata' ORDER BY id",
                (workspace, customer_id),
            )
            return [_rule(r) for r in await cur.fetchall()]

    async def _propose(
        self, workspace: str, customer_id: str, proposal: tuple[str, str, str, str], run_id: str, actor: str, evidence: str
    ) -> None:
        kind, key, value, family = proposal
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                """INSERT INTO memory_rule (workspace, customer_id, kind, key, value, family, status, evidence, run_id, proposed_by)
                   VALUES (%s, %s, %s, %s, %s, %s, 'proposta', %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id""",
                (workspace, customer_id, kind, key, value, family, evidence[:300], run_id, actor),
            )
            if row := await cur.fetchone():
                await audit(
                    conn,
                    workspace,
                    actor,
                    "regola.proposta",
                    str(row["id"]),
                    {"cliente": customer_id, "tipo": kind, "chiave": key, "valore": value},
                )

    async def decide_rule(self, workspace: str, rule_id: int, action: str, actor: str, role: str) -> None:
        target = {
            "approva": ("proposta", mem.APPROVED),
            "respingi": ("proposta", mem.REJECTED),
            "revoca": ("approvata", mem.REVOKED),
        }.get(action)
        if target is None:
            raise Refused("Azione non prevista.")
        if role != "responsabile":
            raise Refused("Solo un responsabile può decidere sulle regole.")
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(816203, hashtext(%s))", (workspace,))
            cur = await conn.execute(
                "SELECT * FROM memory_rule WHERE id = %s AND workspace = %s FOR UPDATE", (rule_id, workspace)
            )
            row = await cur.fetchone()
            if row is None:
                raise Refused("Regola inesistente.")
            if row["status"] != target[0]:
                raise Refused("La regola è già stata decisa.")
            if action == "approva":
                cur = await conn.execute(
                    "SELECT * FROM memory_rule WHERE workspace = %s AND customer_id = %s AND status = 'approvata'",
                    (workspace, row["customer_id"]),
                )
                clash = mem.conflicts(_rule(row), [_rule(r) for r in await cur.fetchall()])
                if clash:
                    raise Refused(f"È in contraddizione con la regola n. {clash[0].id}: revocarla prima.")
            await conn.execute(
                "UPDATE memory_rule SET status = %s, decided_by = %s, decided_at = now() WHERE id = %s",
                (target[1], actor, rule_id),
            )
            await audit(conn, workspace, actor, f"regola.{target[1]}", str(rule_id), {"regola": _rule(row).says()})

    # --- workspaces ---------------------------------------------------------------------------------------------------
    async def new_demo(self) -> str:
        ws = f"demo-{secrets.token_hex(16)}"
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("INSERT INTO workspace (id, kind) VALUES (%s, 'demo')", (ws,))
            await audit(conn, ws, "sistema", "prova.creata", "", {})
        return ws

    async def purge_demo(self) -> int:
        """Remove demo workspaces nobody touched for a while: mails, runs, checkpoints, audit."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT id FROM workspace WHERE kind = 'demo' AND last_seen < now() - make_interval(secs => %s) LIMIT 50",
                (self.settings.demo_ttl_hours * 3600,),
            )
            old = [r["id"] for r in await cur.fetchall()]
        for ws in old:
            await self.drop_demo(ws)
        return len(old)

    async def drop_demo(self, ws: str) -> None:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT id FROM run WHERE workspace = %s", (ws,))
            threads = [r["id"] for r in await cur.fetchall()]
        for t in threads:
            await self.saver.adelete_thread(t)
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("SELECT set_config('quotedesk.purge', %s, true)", (ws,))
            await conn.execute("DELETE FROM workspace WHERE id = %s AND kind = 'demo'", (ws,))
        for t in threads:  # a step that was running when the rows went away may have written once more
            await self.saver.adelete_thread(t)

    async def _forget_if_gone(self, run_id: str) -> None:
        """The run may have been deleted while this process worked on it: its checkpoints hold the customer's mail and go too."""
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT 1 FROM run WHERE id = %s", (run_id,))
            if await cur.fetchone() is None:
                await self.saver.adelete_thread(run_id)

    async def wait(self, run_id: str, seconds: float = 20.0) -> str:
        """Until the run stops moving (tests, CLI, demo seeding)."""
        end = time.monotonic() + seconds
        status = ""
        while time.monotonic() < end:
            async with self.pool.connection() as conn:
                cur = await conn.execute("SELECT status FROM run WHERE id = %s", (run_id,))
                row = await cur.fetchone()
            status = str(row["status"]) if row else "?"
            if status not in MOVING:
                return status
            await asyncio.sleep(0.05)
        return status

    async def drain(self) -> int:
        """Run everything that is queued, here and now (CLI, simulation)."""
        n = 0
        while row := await self.claim():
            with suppress(Exception):
                await self.execute(row)
            n += 1
        return n


def explain(exc: BaseException) -> str:
    """What the page shows: a sentence for the errors we know, the technical name only for the others."""
    known: tuple[tuple[type[BaseException], str], ...] = (
        (BudgetExceeded, "Limite di calcolo raggiunto"), (NodeTimeout, "Un passo ha superato il tempo massimo"), (StateTooNew, "Lavorazione scritta da una versione più recente del programma"),
        (psycopg.OperationalError, "La base dati non risponde"), (PricingError, "Il calcolo dei prezzi non torna"),
    )  # fmt: skip
    text = next((f"{it}: {exc}" for kind, it in known if isinstance(exc, kind)), f"Errore interno ({type(exc).__name__}: {exc})")
    return text[:240]


def _rule(r: dict[str, Any]) -> Rule:
    return Rule(
        r["id"], r["customer_id"], r["kind"], r["key"], r["value"], r["family"], r["status"], r["evidence"], r["run_id"] or ""
    )


def page_of(row: dict[str, Any], late: list[str]) -> str:
    """What a person has in front of him: the draft (its hash covers lines, parts, holds and confirmations), the question the run
    waits on, and the answers nobody has used."""
    view = row["view"] or {}
    return digest(
        [
            row["id"],
            row["status"],
            row["interrupt_id"],
            (view.get("quote") or {}).get("hash"),
            (view.get("question") or {}).get("id"),
            sorted(late),
        ]
    )[:32]


async def fetch_run(conn: AsyncConnection[Any], workspace: str, run_id: str) -> dict[str, Any] | None:
    cur = await conn.execute(
        "SELECT r.*, e.parsed, e.sender, e.subject, e.sent_on, e.source, e.customer_id AS mail_customer FROM run r JOIN email e ON e.id = r.email_id WHERE r.id = %s AND r.workspace = %s",
        (run_id, workspace),
    )
    row = await cur.fetchone()
    if row is not None:
        cur = await conn.execute("SELECT id FROM reply WHERE run_id = %s AND NOT used ORDER BY id", (run_id,))
        row["page"] = page_of(row, [r["id"] for r in await cur.fetchall()])
    return row


__all__ = ["DONE", "MOVING", "STATUS_IT", "Desk", "Refused", "Settings", "fetch_run", "new_id"]
