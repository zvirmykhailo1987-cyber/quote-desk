# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Postgres: the pool, the schema, the vector table, the audit chain."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import selectors
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from quotedesk.catalogue import Catalogue
from quotedesk.retrieval import EMBED_VERSION, embed, item_text

SQL = Path(__file__).resolve().parent / "sql" / "001_schema.sql"
Pool = AsyncConnectionPool[AsyncConnection[DictRow]]
LOCAL_DSN = "postgresql://quotedesk:quotedesk-local@127.0.0.1:5462/quotedesk"  # the local container of deploy/db


def dsn() -> str:
    return os.environ.get("QUOTEDESK_DSN", LOCAL_DSN)


def loop_factory() -> asyncio.AbstractEventLoop:
    """psycopg's async mode needs a selector loop; Windows defaults to a proactor one."""
    if sys.platform == "win32":
        return asyncio.SelectorEventLoop(selectors.SelectSelector())
    return asyncio.new_event_loop()


def run(coro: Any) -> Any:
    with asyncio.Runner(loop_factory=loop_factory) as runner:
        return runner.run(coro)


def make_pool(url: str | None = None, size: int = 12) -> Pool:
    pool: Pool = AsyncConnectionPool(
        url or dsn(),
        min_size=1,
        max_size=size,
        open=False,
        timeout=10,
        kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0, "connect_timeout": 5},
        check=AsyncConnectionPool.check_connection,
    )
    return pool


async def migrate(pool: Pool, catalogue: Catalogue) -> dict[str, int]:
    """Create or update the schema, the LangGraph checkpoint tables and the catalogue vectors. Safe to run again, also while
    another process is working: where the two lock each other out, this one waits and starts over."""
    for attempt in range(4):
        try:
            return await _migrate(pool, catalogue)
        except psycopg.errors.DeadlockDetected:
            if attempt == 3:
                raise
            await asyncio.sleep(0.3 * (attempt + 1))
    raise AssertionError("unreachable")  # pragma: no cover


async def form_key(pool: Pool) -> bytes:
    """Signs the form tokens of the console: the same for every process of this database, also after a restart."""
    async with pool.connection() as conn:
        await conn.execute("INSERT INTO meta VALUES ('form_key', %s) ON CONFLICT (key) DO NOTHING", (secrets.token_hex(32),))
        cur = await conn.execute("SELECT value FROM meta WHERE key = 'form_key'")
        row = await cur.fetchone()
    assert row is not None
    return str(row["value"]).encode()


async def _migrate(pool: Pool, catalogue: Catalogue) -> dict[str, int]:
    async with pool.connection() as conn:
        await conn.execute("SELECT pg_advisory_lock(816200)")
        try:
            await conn.execute(SQL.read_text(encoding="utf-8").encode(), prepare=False)
            await AsyncPostgresSaver(conn).setup()
            written = await _seed_vectors(conn, catalogue)
            await conn.execute(
                "INSERT INTO workspace (id, kind, role) VALUES ('main', 'main', 'operatore') ON CONFLICT DO NOTHING"
            )
        finally:
            await conn.execute("SELECT pg_advisory_unlock(816200)")
    return {"vectors": written}


async def _seed_vectors(conn: AsyncConnection[Any], catalogue: Catalogue) -> int:
    digest = hashlib.sha256((EMBED_VERSION + "".join(i.sku + item_text(i) for i in catalogue.items)).encode()).hexdigest()
    cur = await conn.execute("SELECT value FROM meta WHERE key = 'vectors'")
    row = await cur.fetchone()
    if row and row["value"] == digest:
        return 0
    async with conn.transaction():
        await conn.execute("DELETE FROM catalogue_vector")
        async with conn.cursor() as c:
            await c.executemany(
                "INSERT INTO catalogue_vector (sku, embedding) VALUES (%s, %s::vector)",
                [(i.sku, "[" + ",".join(f"{v:g}" for v in embed(item_text(i))) + "]") for i in catalogue.items],
            )
        await conn.execute(
            "INSERT INTO meta VALUES ('vectors', %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (digest,)
        )
    return len(catalogue.items)


# audit ----------------------------------------------------------------------------------------------------------------
GENESIS = "0" * 64


def canonical(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def digest(data: Any) -> str:
    return hashlib.sha256(canonical(data).encode()).hexdigest()


def chain_hash(prev: str, workspace: str, seq: int, at: datetime, actor: str, action: str, subject: str, data: Any) -> str:
    return digest([prev, workspace, seq, at.astimezone(UTC).isoformat(timespec="microseconds"), actor, action, subject, data])


async def audit(
    conn: AsyncConnection[Any], workspace: str, actor: str, action: str, subject: str, data: dict[str, Any] | None = None
) -> None:
    """Append one entry. Serialised per workspace, so the chain never forks; runs inside the caller's transaction."""
    clean = json.loads(canonical(data or {}))
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(816201, hashtext(%s))", (workspace,))
        cur = await conn.execute("SELECT seq, hash FROM audit WHERE workspace = %s ORDER BY seq DESC LIMIT 1", (workspace,))
        last = await cur.fetchone()
        seq, prev = (last["seq"] + 1, last["hash"]) if last else (1, GENESIS)
        at = datetime.now(UTC)
        h = chain_hash(prev, workspace, seq, at, actor, action, subject, clean)
        await conn.execute(
            "INSERT INTO audit VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (workspace, seq, at, actor, action, subject, Jsonb(clean), prev, h),
        )
        await conn.execute(
            "INSERT INTO audit_head VALUES (%s, %s, %s) ON CONFLICT (workspace) DO UPDATE SET seq = excluded.seq, hash = excluded.hash",
            (workspace, seq, h),
        )


async def audit_head(conn: AsyncConnection[Any], workspace: str) -> str:
    """Number and hash of the last entry: written down somewhere else, it also shows a chain rewritten as a whole."""
    cur = await conn.execute("SELECT seq, hash FROM audit_head WHERE workspace = %s", (workspace,))
    row = await cur.fetchone()
    return f"{row['seq']}:{row['hash'][:16]}" if row else ""


async def verify_audit(conn: AsyncConnection[Any], workspace: str) -> tuple[bool, int, str]:
    """(intact, entries, what is wrong)."""
    cur = await conn.execute("SELECT * FROM audit WHERE workspace = %s ORDER BY seq", (workspace,))
    prev, n = GENESIS, 0
    for row in await cur.fetchall():
        n += 1
        if row["seq"] != n:
            return False, n, f"manca la voce {n}"
        if row["prev_hash"] != prev:
            return False, n, f"la voce {n} non segue la precedente"
        if chain_hash(prev, workspace, n, row["at"], row["actor"], row["action"], row["subject"], row["data"]) != row["hash"]:
            return False, n, f"la voce {n} è stata modificata"
        prev = row["hash"]
    cur = await conn.execute("SELECT seq, hash FROM audit_head WHERE workspace = %s", (workspace,))
    head = await cur.fetchone()
    if (head["seq"], head["hash"]) != (n, prev) if head else n:
        return False, n, f"mancano le ultime voci: ce n'erano {head['seq']}" if head else "manca la testa della catena"
    return True, n, ""
