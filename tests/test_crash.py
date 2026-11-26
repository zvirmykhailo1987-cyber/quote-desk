# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Kill the process in the middle of a node, for real, and let another process finish the run."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time

import pytest
from conftest import CLEAR, DSN, ROOT, decision, get, mail, new_ws, ready, rows, settings

from quotedesk.desk import Desk

WORKER = """
import asyncio, sys
from datetime import date
from quotedesk import db
from quotedesk.catalogue import default_catalogue
from quotedesk.desk import Desk, Settings
async def main():
    pool = db.make_pool(size=4); await pool.open()
    d = Desk(pool, default_catalogue(), Settings(today=date(2026, 11, 24), lease_seconds=1.5))
    await d.drain()
db.run(main())
"""


class Died(BaseException):
    """Not an Exception: nothing in the code may catch it, as nothing catches a killed process."""


async def kill_at(node: str, tmp_path) -> None:
    """Start a worker process that stops inside ``node``, and kill it there (TerminateProcess / SIGKILL)."""
    marker = tmp_path / "reached"
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT / "src"),
        "QUOTEDESK_DSN": DSN,
        "QUOTEDESK_HOLD_AT": f"{node}:120",
        "QUOTEDESK_HOLD_FILE": str(marker),
        "PYTHONUTF8": "1",
    }
    p = subprocess.Popen([sys.executable, "-c", WORKER], env=env, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    end = time.monotonic() + 30
    while not marker.exists() and time.monotonic() < end and p.poll() is None:
        await asyncio.sleep(0.05)
    reached = marker.exists()
    p.kill()
    _, err = p.communicate()
    marker.unlink(missing_ok=True)
    assert reached, err.decode(errors="replace")[-800:]
    await asyncio.sleep(1.7)  # the dead process's lease runs out


async def counts(desk, run_id, node):
    e = await rows(desk, "SELECT type FROM run_event WHERE run_id = %s AND node = %s", run_id, node)
    return sum(x["type"] == "inizio" for x in e), sum(x["type"] == "fine" for x in e)


@pytest.mark.parametrize("node", ["conta", "cerca", "calcola", "bozza"])
async def test_killed_while_working(desk, pool, cat, tmp_path, node):
    ws = await new_ws(desk)
    run_id, _ = await desk.ingest(ws, mail(CLEAR, mid=f"<{node}@crash>"), "incollata")
    await kill_at(node, tmp_path)
    assert (await get(desk, ws, run_id))["status"] == "in_corso"
    await Desk(pool, cat, settings()).drain()
    r = await get(desk, ws, run_id)
    assert r["status"] == "da_approvare" and r["recovered"] == 1
    assert (await counts(desk, run_id, "ingresso")) == (1, 1)  # finished steps are not done again
    assert (await counts(desk, run_id, "leggi_regole")) == (1, 1)
    assert (await counts(desk, run_id, node)) == (2, 1)  # the interrupted one is
    _, _, clean = await ready(desk, CLEAR)
    assert (
        r["view"]["quote"]["lines"] == clean["view"]["quote"]["lines"]
        and r["view"]["quote"]["totals"] == clean["view"]["quote"]["totals"]
    )


async def test_killed_between_approval_and_sending(desk, pool, cat, tmp_path):
    ws, run_id, r = await ready(desk)
    await desk.decide(ws, run_id, decision(r, "approva"))
    await kill_at("invio", tmp_path)
    assert await rows(desk, "SELECT 1 FROM outbox WHERE run_id = %s", run_id) == []
    await Desk(pool, cat, settings()).drain()
    assert (await get(desk, ws, run_id))["status"] == "inviato"
    assert len(await rows(desk, "SELECT 1 FROM outbox WHERE run_id = %s", run_id)) == 1


async def test_killed_after_the_outbox_write_but_before_the_checkpoint(desk, pool, cat, monkeypatch):
    """The worst moment: the message is in the outbox, the graph does not know. It must not be written twice."""
    ws, run_id, r = await ready(desk)
    await desk.decide(ws, run_id, decision(r, "approva"))
    real = desk._write_outbox

    async def write_then_die(*a):
        await real(*a)
        raise Died

    d2 = Desk(pool, cat, settings())
    d2.deps.write_outbox = write_then_die
    row = await d2.claim()
    with pytest.raises(Died):
        await d2.execute(row)
    assert len(await rows(desk, "SELECT 1 FROM outbox WHERE run_id = %s", run_id)) == 1
    async with pool.connection() as conn:
        await conn.execute("UPDATE run SET lease_until = now() - interval '1 second' WHERE id = %s", (run_id,))
    await desk.drain()
    r = await get(desk, ws, run_id)
    out = await rows(desk, "SELECT number FROM outbox WHERE run_id = %s", run_id)
    assert r["status"] == "inviato" and [o["number"] for o in out] == [r["view"]["result"]["number"]]
    assert (await rows(desk, "SELECT last FROM quote_number WHERE workspace = %s", ws))[0]["last"] == 1


async def test_waiting_for_a_person_survives_any_number_of_processes(desk, pool, cat):
    ws, run_id, r = await ready(desk)
    for _ in range(3):
        await Desk(pool, cat, settings()).drain()
        assert (await get(desk, ws, run_id))["interrupt_id"] == r["interrupt_id"]
    d = Desk(pool, cat, settings())
    await d.decide(ws, run_id, decision(r, "approva"))
    await Desk(pool, cat, settings()).drain()
    assert (await get(desk, ws, run_id))["status"] == "inviato"
