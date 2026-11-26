# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""A database of its own for each test session, on the server QUOTEDESK_TEST_DSN names (default: the local container)."""

from __future__ import annotations

import asyncio
import os
import re
import sys
from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path
from typing import Any

import psycopg
import pytest
import pytest_asyncio

ADMIN = os.environ.get("QUOTEDESK_TEST_DSN", "postgresql://quotedesk:quotedesk-local@127.0.0.1:5462/quotedesk")
NAME = f"qd_test_{os.getpid()}"
DSN = (
    re.sub(r"/[^/?]+(\?|$)", rf"/{NAME}\1", ADMIN) + "?options=-csynchronous_commit%3Doff"
)  # what dies in the tests is us, not Postgres
os.environ["QUOTEDESK_DSN"] = DSN
os.environ["QUOTEDESK_DEMO"] = "1"
os.environ.pop("ANTHROPIC_API_KEY", None)
TODAY = date(2026, 11, 24)
ROOT = Path(__file__).resolve().parents[1]

from quotedesk import db  # noqa: E402
from quotedesk.account import part_id  # noqa: E402
from quotedesk.catalogue import Catalogue, default_catalogue  # noqa: E402
from quotedesk.desk import Desk, Settings, fetch_run  # noqa: E402
from quotedesk.matching import Matcher  # noqa: E402
from quotedesk.retrieval import BM25, Hybrid, MemoryVectors  # noqa: E402


@pytest.fixture(scope="session")
def event_loop_policy() -> Any:
    if sys.platform == "win32":
        return asyncio.WindowsSelectorEventLoopPolicy()
    return asyncio.DefaultEventLoopPolicy()


@pytest.fixture(scope="session")
def cat() -> Catalogue:
    return default_catalogue()


@pytest.fixture(scope="session")
def matcher(cat: Catalogue) -> Matcher:
    return Matcher(cat, Hybrid(MemoryVectors(cat.items), BM25(cat.items)))


@pytest.fixture(scope="session")
def database() -> Any:
    with psycopg.connect(ADMIN, autocommit=True, connect_timeout=5) as conn:
        conn.execute(f'CREATE DATABASE "{NAME}"')
    yield DSN
    with psycopg.connect(ADMIN, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE "{NAME}" WITH (FORCE)')


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def pool(database: str, cat: Catalogue) -> AsyncIterator[Any]:
    p = db.make_pool(database, size=12)
    await p.open(wait=True, timeout=15)
    await db.migrate(p, cat)
    yield p
    await p.close()


def settings(**kw: Any) -> Settings:
    return Settings(today=TODAY, poll_seconds=0.05, **kw)


@pytest_asyncio.fixture(loop_scope="session")
async def desk(pool: Any, cat: Catalogue) -> AsyncIterator[Desk]:
    d = Desk(pool, cat, settings())
    yield d
    await d.stop()


async def new_ws(desk: Desk) -> str:
    return await desk.new_demo()


async def get(desk: Desk, ws: str, run_id: str) -> dict[str, Any]:
    async with desk.pool.connection() as conn:
        row = await fetch_run(conn, ws, run_id)
    assert row is not None
    return row


async def rows(desk: Desk, sql: str, *args: Any) -> list[dict[str, Any]]:
    async with desk.pool.connection() as conn:
        cur = await conn.execute(sql, args)
        return await cur.fetchall()


def mail(
    body: str, sender: str = "giulia.rossetto@officine-brenta.example", subject: str = "Richiesta preventivo", mid: str = ""
) -> str:
    extra = f"Message-ID: {mid}\n" if mid else ""
    return f"Da: Giulia Rossetto <{sender}>\nOggetto: {subject}\nData: 2026-11-23\n{extra}\n{body}\n"


CLEAR = "Buongiorno, preventivo per:\n- 500 viti TE M8x35 8.8 zincate\n- 10 cuscinetti 6204 2RS\n"
OPEN = "Buongiorno, preventivo per:\n- 500 viti TE M8x35 8.8 zincate\n- 400 rondelle piane M8\n"


async def ready(desk: Desk, body: str = CLEAR, **kw: Any) -> tuple[str, str, dict[str, Any]]:
    """A workspace with one processed request."""
    ws = await new_ws(desk)
    run_id, _ = await desk.ingest(ws, mail(body, **kw), "incollata")
    await desk.drain()
    return ws, run_id, await get(desk, ws, run_id)


def decision(r: dict[str, Any], action: str, role: str = "operatore", **kw: Any) -> dict[str, Any]:
    return {"action": action, "actor": "Prova", "role": role, "quote_hash": r["view"]["quote"]["hash"], "page": r["page"], **kw}


async def keep(desk: Desk, ws: str, run_id: str, **kw: Any) -> dict[str, Any]:
    """A person decides every held line as it is, with the open parts in front of him."""
    r = await get(desk, ws, run_id)
    edits = [{"n": m["n"], "keep": True} for m in r["view"]["matches"].values() if m["held"]]
    await desk.decide(ws, run_id, decision(r, "correggi", edits=edits, **kw))
    await desk.drain()
    return await get(desk, ws, run_id)


def acks(r: dict[str, Any]) -> list[str]:
    return [part_id(u) for u in r["view"]["reading"]["unread"] if part_id(u) not in (r["view"].get("confirmed") or [])]
