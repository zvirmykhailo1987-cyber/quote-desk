# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""What surrounds every node of the graph: a trace, a time limit, a budget, and the list of tools it may touch."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from langgraph.errors import GraphBubbleUp
from psycopg.types.json import Jsonb

from quotedesk.db import Pool

State = dict[str, Any]
NodeFn = Callable[[State], Awaitable[State]]


#: Version of the checkpointed state. A run waits for weeks, so a process meets checkpoints of older releases: they are brought
#: up to date when a node reads them. Those of a newer release are refused with a clear error and can be retried after the upgrade.
STATE_VERSION = 4


class StateTooNew(RuntimeError):
    """The checkpoint was written by a newer release."""


def _v1_to_v2(s: State) -> State:
    """1 -> 2: drafts did not carry the text that goes out; open parts did not say which lines they concern."""
    reading = dict(s.get("reading") or {})
    if reading:
        reading["unread"] = [{"lines": [], **u} for u in reading.get("unread", [])]
        reading.setdefault("headings", [])
        reading.setdefault("table_heads", [])
        s["reading"] = reading
    return s


def _v2_to_v3(s: State) -> State:
    """2 -> 3: one approval may not release parts it never saw; matches tell apart what is wrong in the line from what holds it."""
    s.setdefault("context_ok", "")
    s["matches"] = (
        {k: {"held": "", "sure": bool(m.get("ready")), **m} for k, m in (s.get("matches") or {}).items()}
        or s.get("matches")
        or {}
    )
    return s


def _v3_to_v4(s: State) -> State:
    """3 -> 4: one confirmation of everything became one of each part. The old one is dropped: the person is asked again."""
    s.pop("context_ok", None)
    s.setdefault("confirmed", [])
    s.setdefault("kind_ok", False)
    return s


MIGRATIONS: dict[int, Callable[[State], State]] = {1: _v1_to_v2, 2: _v2_to_v3, 3: _v3_to_v4}


def upgrade(state: State) -> State:
    v = int(state.get("v") or 1) if state.get("reading") or state.get("quote") else int(state.get("v") or STATE_VERSION)
    if v > STATE_VERSION:
        raise StateTooNew(f"stato in versione {v}, questo programma conosce la {STATE_VERSION}: aggiornare e riprovare")
    out = dict(state)
    while v < STATE_VERSION:
        out = MIGRATIONS[v](out)
        v += 1
    out["v"] = STATE_VERSION
    return out


class ToolDenied(PermissionError):
    """A node asked for a tool that is not on its list."""


class BudgetExceeded(RuntimeError):
    """The run reached its limit of calls, money or lines."""


class NodeTimeout(TimeoutError):
    """A node took longer than its limit."""


#: node -> tools. Reading never prices, pricing never sends, and only `invio` and `domanda` touch the outbox,
#: where a recorded approval of exactly this content is required again (see Desk.write_outbox).
PERMISSIONS: dict[str, frozenset[str]] = {
    "ingresso": frozenset({"customer.lookup"}),
    "leggi_regole": frozenset(),
    "conta": frozenset(),
    "leggi_modello": frozenset({"model.read"}),
    "verifica_citazioni": frozenset(),
    "cerca": frozenset({"catalogue.search", "memory.read"}),
    "contraddizioni": frozenset(),
    "calcola": frozenset({"price.compute"}),
    "verifica_totali": frozenset({"price.compute"}),
    "bozza": frozenset(),
    "approvazione": frozenset({"memory.read", "price.compute"}),
    "correggi": frozenset({"memory.propose"}),
    "domanda": frozenset({"outbox.write"}),
    "attesa_cliente": frozenset(),
    "risposta_cliente": frozenset(),
    "invio": frozenset({"outbox.write", "memory.read", "price.compute"}),
    "chiudi": frozenset(),
}
GRAPH_OF = {n: "lettore" for n in ("leggi_regole", "conta", "leggi_modello", "verifica_citazioni")} | {
    n: "prezzatore" for n in ("cerca", "contraddizioni", "calcola", "verifica_totali")
}
NODE_IT = {
    "ingresso": "Ingresso", "leggi_regole": "Lettura", "conta": "Conti del testo", "leggi_modello": "Modello", "verifica_citazioni": "Verifica citazioni",
    "cerca": "Ricerca", "contraddizioni": "Contraddizioni", "calcola": "Prezzi", "verifica_totali": "Verifica totali", "bozza": "Bozza", "approvazione": "Approvazione",
    "correggi": "Correzione", "domanda": "Domanda al cliente", "attesa_cliente": "Attesa cliente", "risposta_cliente": "Risposta del cliente", "invio": "Invio", "chiudi": "Chiusura",
}  # fmt: skip


@dataclass(frozen=True)
class Limits:
    max_tool_calls: int = 400
    max_model_calls: int = 2
    max_usd: Decimal = Decimal("0.05")
    node_seconds: float = 20.0
    search_seconds: float = 4.0


class Tracer:
    """One row per node start and end. Written as it happens, so a live page and a post-mortem read the same thing."""

    def __init__(self, pool: Pool | None, pace_ms: int = 0) -> None:
        self.pool = pool
        self.pace_ms = pace_ms
        self.memory: list[dict[str, Any]] = []  # used when there is no database (evals, tests)

    async def event(
        self,
        run_id: str,
        node: str,
        type_: str,
        *,
        ms: float | None = None,
        usage: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        u = usage or {}
        graph = GRAPH_OF.get(node, "preventivo")
        row = (
            run_id,
            graph,
            node,
            type_,
            ms,
            int(u.get("tokens_in", 0)),
            int(u.get("tokens_out", 0)),
            Decimal(str(u.get("cost_usd", 0))),
        )
        if self.pool is None:
            self.memory.append(
                {
                    "run_id": run_id,
                    "graph": graph,
                    "node": node,
                    "type": type_,
                    "ms": ms,
                    "tokens_in": row[5],
                    "tokens_out": row[6],
                    "cost_usd": row[7],
                    "data": data or {},
                }
            )
            return
        async with self.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO run_event (run_id, graph, node, type, ms, tokens_in, tokens_out, cost_usd, data) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (*row, Jsonb(data or {})),
            )


@dataclass
class Ctx:
    """Handed to a node: the only way it reaches a tool."""

    node: str
    run_id: str
    limits: Limits
    spent: dict[str, Any]
    usage: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    tools: dict[str, int] = field(default_factory=dict)

    def allow(self, tool: str) -> None:
        if tool not in PERMISSIONS.get(self.node, frozenset()):
            raise ToolDenied(f"{self.node} non può usare {tool}")
        self.tools[tool] = self.tools.get(tool, 0) + 1
        self.spent["tool_calls"] = int(self.spent.get("tool_calls", 0)) + 1
        if self.spent["tool_calls"] > self.limits.max_tool_calls:
            raise BudgetExceeded("limite di chiamate agli strumenti raggiunto")
        if tool == "model.read":
            self.spent["model_calls"] = int(self.spent.get("model_calls", 0)) + 1
            if self.spent["model_calls"] > self.limits.max_model_calls:
                raise BudgetExceeded("limite di chiamate al modello raggiunto")
            if Decimal(str(self.spent.get("usd", "0"))) >= self.limits.max_usd:
                raise BudgetExceeded("limite di spesa raggiunto")

    def charge(self, tokens_in: int, tokens_out: int, usd: float | Decimal) -> None:
        self.usage = {
            "tokens_in": self.usage.get("tokens_in", 0) + tokens_in,
            "tokens_out": self.usage.get("tokens_out", 0) + tokens_out,
            "cost_usd": str(Decimal(str(self.usage.get("cost_usd", "0"))) + Decimal(str(usd))),
        }
        self.spent["usd"] = str(Decimal(str(self.spent.get("usd", "0"))) + Decimal(str(usd)))


def node(
    name: str, fn: Callable[[State, Ctx], Awaitable[State]], tracer: Tracer, limits: Limits, *, interrupts: bool = False
) -> NodeFn:
    """Wrap a node function with trace, timeout and budget. Nodes that interrupt are not timed: a person takes hours."""

    async def wrapped(state: State) -> State:
        state = upgrade(state)
        run_id = state["run_id"]
        spent = dict(state.get("spent") or {})
        ctx = Ctx(name, run_id, limits, spent)
        if tracer.pace_ms:
            await asyncio.sleep(tracer.pace_ms / 1000)
        if not interrupts:
            await tracer.event(run_id, name, "inizio")
            await _test_hook(name)
        t0 = time.perf_counter()
        try:
            if interrupts:
                out = await fn(state, ctx)
                await tracer.event(run_id, name, "inizio")
            else:
                async with asyncio.timeout(limits.node_seconds):
                    out = await fn(state, ctx)
        except TimeoutError as exc:
            ms = (time.perf_counter() - t0) * 1000
            await tracer.event(run_id, name, "errore", ms=ms, data={"errore": f"oltre {limits.node_seconds:g} s"})
            raise NodeTimeout(f"{name}: oltre {limits.node_seconds:g} s") from exc
        except Exception as exc:
            if isinstance(exc, GraphBubbleUp):  # an interrupt is not an error
                raise
            ms = (time.perf_counter() - t0) * 1000
            await tracer.event(run_id, name, "errore", ms=ms, data={"errore": f"{type(exc).__name__}: {str(exc)[:200]}"})
            raise
        ms = (time.perf_counter() - t0) * 1000
        data: dict[str, Any] = {}
        if ctx.tools:
            data["strumenti"] = ctx.tools
        if ctx.notes:
            data["note"] = ctx.notes[:8]
        await tracer.event(run_id, name, "fine", ms=None if interrupts else ms, usage=ctx.usage, data=data)
        return {**out, "spent": spent, "v": STATE_VERSION}

    return wrapped


async def _test_hook(name: str) -> None:
    """Crash tests kill the process while it waits here. Off unless the environment names this node."""
    spec = os.environ.get("QUOTEDESK_HOLD_AT", "")
    if spec and spec.partition(":")[0] == name:
        marker = os.environ.get("QUOTEDESK_HOLD_FILE")
        if marker:
            with open(marker, "w", encoding="utf-8") as f:  # noqa: ASYNC230 - test hook
                f.write(name)
        await asyncio.sleep(float(spec.partition(":")[2] or 600))
