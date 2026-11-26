# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""A month at the desk: 22 working days of synthetic mail through the real service on Postgres, with processes that die.

    python scripts/simulate.py           # writes docs/simulation.json
    python scripts/simulate.py --check   # must match the committed file (timing left out)

The same month runs twice: with memory (on Fridays a manager approves the proposed rules) and without. The simulated
operator knows the truth of the OPEN lines and settles them; where lines are only held by parts nobody understood, he confirms
each part that may be confirmed, or decides each line (every one of these is a decision). Lines the system took by itself he does not look at, so a wrong one goes out and is counted. Some mail arrives twice. Some runs lose their process at a random step.
Customers with habits (their own codes, a finish they never write) are what memory can learn; the share is an
assumption of this script, so read the difference, not the level.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import sys
import time
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import psycopg

from quotedesk import db, evals
from quotedesk.account import confirmable, part_id
from quotedesk.catalogue import default_catalogue
from quotedesk.desk import Desk, Refused, Settings, fetch_run
from quotedesk.synth import emails
from quotedesk.synth.emails import Mail, Want, envelope

OUT = ROOT / "docs" / "simulation.json"
DAYS, PER_DAY = 22, 14
FIRST = date(2026, 11, 2)
CRASH, TWICE = 0.06, 0.04


class Died(BaseException):
    """A process that is gone: nothing may catch it."""


def month(cat: Any) -> list[tuple[int, Mail]]:
    """The mail of the month: 60% of the usual kinds, 40% from customers with habits."""
    r = random.Random(20261102)
    customers = sorted(cat.customers.values(), key=lambda c: c.id)
    coders = customers[:5]
    quiet = customers[5:9]  # never write the finish, always mean zinc plated
    codes: dict[str, list[tuple[str, str]]] = {}
    for c in coders:
        items = r.sample([i for i in cat.items if i.active and i.unit == "PZ"], 4)
        codes[c.id] = [(f"{c.name[:2].upper()}-{r.randint(100, 999)}", i.sku) for i in items]
    zinc = [
        i
        for f in ("dado", "rondella", "rondella_larga", "grower", "barra")
        for i in cat.by_family[f]
        if i.attrs.get("mat") == "zincato"
    ]
    out: list[tuple[int, Mail]] = []
    for n in range(DAYS * PER_DAY):
        day = n // PER_DAY
        when = FIRST + timedelta(days=day + 2 * (day // 5))
        x = r.random()
        if x < 0.2:
            c = r.choice(coders)
            wants = []
            for code, sku in r.sample(codes[c.id], 2):
                q = str(r.choice([50, 100, 200]))
                wants.append(Want(f"nostro codice {code}", q, "PZ", "ok", sku, [sku], qty_item=q))
            wants += emails.lines_for(r, cat, 1)
            out.append((day, habit_mail(r, c, wants, when, n)))
        elif x < 0.4:
            c = r.choice(quiet)
            wants = []
            for i in r.sample(zinc, 2):
                q = str(r.choice([1, 2, 5]) * max(i.pack, 10))
                text = emails.WRITERS[i.family][2](r, {"thread": i.attrs["thread"]}, False)
                wants.append(Want(text, q, "PZ", "ok", i.sku, [i.sku], qty_item=q))
            wants += emails.lines_for(r, cat, 1)
            out.append((day, habit_mail(r, c, wants, when, n)))
        else:
            cls = r.choice(emails.CLASSES)
            out.append((day, emails.make(cls, 5000 + n, cat, day=when)))
    return out


def habit_mail(r: random.Random, c: Any, wants: list[Want], when: date, n: int) -> Mail:
    rows = "\n".join(f"- {emails.phrase(r, w)}" for w in wants)
    return Mail(
        f"hab-{n}",
        "abitudine",
        envelope(r, c, f"Buongiorno,\npreventivo per:\n{rows}\n\nGrazie\n{c.contact}", "Richiesta preventivo", when, f"hab-{n}"),
        "richiesta",
        c.id,
        wants,
        when.isoformat(),
    )


class Month:
    def __init__(self, pool: Any, cat: Any, memory: bool) -> None:
        self.pool, self.cat, self.memory = pool, cat, memory
        self.r = random.Random(7)
        self.n = {"mails": 0, "duplicates_received": 0, "duplicate_runs": 0, "runs_for_a_person": 0, "closed_alone": 0, "lines": 0, "lines_alone": 0, "lines_alone_wrong": 0, "lines_held": 0, "parts_confirmed": 0, "lines_kept_one_by_one": 0, "decisions": 0, "approvals": 0, "approvals_with_unread_parts": 0,
                  "questions_sent": 0, "crashes": 0, "recovered": 0, "stuck": 0, "duplicates": 0, "quotes_sent": 0, "lines_sent": 0, "wrong_sent": 0, "rules_approved": 0, "lines_by_memory": 0}  # fmt: skip
        self.weekly: list[dict[str, int]] = []
        self.wrong: list[dict[str, Any]] = []

    def desk(self, day: date) -> Desk:
        return Desk(self.pool, self.cat, Settings(today=day, lease_seconds=0.2))

    async def drain(self, day: date, run_id: str) -> None:
        """Work the queue; sometimes the process dies at the start of a random step and another one takes over."""
        if self.r.random() < CRASH:
            d = self.desk(day)
            left = [self.r.randint(1, 7)]
            real = d.tracer.event

            async def event(rid: str, node: str, type_: str, **kw: Any) -> None:
                if type_ == "inizio":
                    left[0] -= 1
                    if left[0] == 0:
                        raise Died
                await real(rid, node, type_, **kw)

            d.tracer.event = event  # type: ignore[method-assign]
            try:
                row = await d.claim()
                if row:
                    await d.execute(row)
            except Died:
                self.n["crashes"] += 1
                await asyncio.sleep(0.25)  # its lease runs out
        await self.desk(day).drain()

    async def run(self, ws: str, mails: list[tuple[int, Mail]]) -> None:
        for i, (day_n, m) in enumerate(mails):
            day = date.fromisoformat(m.sent)
            desk = self.desk(day)
            run_id, _ = await desk.ingest(ws, m.raw, "cli")
            self.n["mails"] += 1
            if self.r.random() < TWICE:
                again, new2 = await desk.ingest(ws, m.raw, "cli")
                self.n["duplicates_received"] += 1
                self.n["duplicate_runs"] += again != run_id or new2
            await self.drain(day, run_id)
            await self.operate(ws, run_id, m, day)
            last = i + 1 == len(mails) or mails[i + 1][0] != day_n
            if last and day.weekday() == 4:
                await self.friday(ws, day)

    async def get(self, ws: str, run_id: str) -> dict[str, Any]:
        async with self.pool.connection() as conn:
            row = await fetch_run(conn, ws, run_id)
        assert row is not None
        return row

    async def operate(self, ws: str, run_id: str, m: Mail, day: date) -> None:
        row = await self.get(ws, run_id)
        if row["status"] == "chiuso":
            self.n["closed_alone"] += 1
            return
        if row["status"] != "da_approvare":
            self.n["stuck"] += 1
            return
        self.n["runs_for_a_person"] += 1
        truth = m.truth()["lines"] if m.kind == "richiesta" else []
        pred = row["view"]["reading"]["lines"]
        pairs = {pred[a]["n"]: truth[b] for a, b in evals.align(pred, truth)}
        matches = row["view"]["matches"]
        self.n["lines"] += len(matches)
        for k, x in matches.items():
            t = pairs.get(int(k))
            self.n["lines_held"] += bool(x["sure"] and x["held"])
            if x["ready"]:
                self.n["lines_alone"] += 1
                self.n["lines_by_memory"] += x["how"] == "memory"
                if not self.right(x, t):
                    self.n["lines_alone_wrong"] += 1
                    self.wrong.append(
                        {
                            "mail": m.id,
                            "read": x["quote"],
                            "taken": x["sku"],
                            "qty": x["qty"],
                            "truth": t and t["text"],
                            "truth_sku": t and t["sku"],
                            "truth_qty": t and t["qty_item"],
                        }
                    )
        for _ in range(6):
            row = await self.get(ws, run_id)
            if row["status"] != "da_approvare":
                break
            q, matches = row["view"]["quote"], row["view"]["matches"]
            base = {"actor": "Operatore simulato", "role": "responsabile", "quote_hash": q["hash"], "page": row["page"]}
            edits, ask, keep = [], False, []
            for n in q["open"]:
                t = pairs.get(n)
                if matches[str(n)]["sure"] and self.right(matches[str(n)], t):
                    keep.append(n)
                    continue
                if t and t["sku"]:
                    e: dict[str, Any] = {"n": n, "sku": t["sku"]}
                    if t["qty_item"] and matches[str(n)]["qty"] != t["qty_item"]:
                        e["qty"] = t["qty_item"]
                    elif not matches[str(n)]["qty"] or matches[str(n)]["qty_why"]:
                        e["qty"] = t["qty_item"] or "10"
                    edits.append(e)
                elif t and t["why"] == "ambiguous" and q["questions"] and not row["view"].get("question"):
                    ask = True
                else:
                    edits.append({"n": n, "exclude": True})
            # a part that may be confirmed is confirmed, one by one; where others remain the lines are decided one by one
            reading, done = row["view"]["reading"], row["view"].get("confirmed") or []
            parts = {part_id(u): u for u in reading["unread"]}
            confirm = (
                [i for i, u in parts.items() if confirmable(u) and i not in done]
                if any(matches[str(n)]["held"] for n in keep)
                else []
            )
            if set(parts) - set(done) - set(confirm):
                confirm = []
                edits += [{"n": n, "keep": True} for n in keep]
            kind_ok = reading["kind"] != "richiesta" and not row["view"].get("kind_ok") and bool(keep or edits)
            final = any(u.get("final") for u in parts.values())
            desk = self.desk(day)
            try:
                if final:
                    await desk.decide(ws, run_id, {**base, "action": "rifiuta"})
                elif edits or confirm or kind_ok:
                    self.n["decisions"] += len(edits) + len(confirm) + kind_ok
                    self.n["parts_confirmed"] += len(confirm)
                    self.n["lines_kept_one_by_one"] += sum(1 for e in edits if e.get("keep"))
                    await desk.decide(
                        ws, run_id, {**base, "action": "correggi", "edits": edits, "confirm": confirm, "kind_ok": kind_ok}
                    )
                elif ask:
                    self.n["decisions"] += 1
                    self.n["questions_sent"] += 1
                    await desk.decide(ws, run_id, {**base, "action": "chiedi"})
                    await self.drain(day, run_id)
                    asked = (await self.get(ws, run_id))["view"]["question"]["lines"]
                    parts = []
                    for i, n in enumerate(asked, 1):
                        sku = pairs[n]["skus"][0] if n in pairs and pairs[n]["skus"] else ""
                        parts.append(f"{i}) {self.cat.by_sku[sku].desc}" if sku else f"{i}) non importa")
                        if n in pairs and sku:
                            pairs[n] = {**pairs[n], "sku": sku, "expect": "ok"}
                    await desk.decide(
                        ws, run_id, {"action": "risposta", "text": "\n".join(parts), "actor": "cliente", "role": "cliente"}
                    )
                elif q["lines"]:
                    self.n["approvals"] += 1
                    left = [i for i in parts if i not in done]
                    self.n["approvals_with_unread_parts"] += bool(left)
                    await desk.decide(ws, run_id, {**base, "action": "approva", "ack_parts": left})
                else:
                    await desk.decide(ws, run_id, {**base, "action": "rifiuta"})
            except Refused as exc:
                self.n["stuck"] += 1
                print("refused:", run_id, m.id, exc)
                return
            await self.drain(day, run_id)
        row = await self.get(ws, run_id)
        if row["status"] in ("da_approvare", "attesa_cliente", "errore", "in_corso", "in_coda"):
            self.n["stuck"] += 1
            print("left:", run_id, m.id, row["status"], row["error"])
        if row["status"] == "inviato":
            self.n["quotes_sent"] += 1
            for x in row["view"]["quote"]["lines"]:
                self.n["lines_sent"] += 1
                self.n["wrong_sent"] += not self.right({"sku": x["sku"], "qty": x["qty_asked"]}, pairs.get(x["n"]))

    @staticmethod
    def right(x: dict[str, Any], t: dict[str, Any] | None) -> bool:
        if t is None or not t["sku"] or x["sku"] != t["sku"]:
            return False
        return not t["qty_item"] or Decimal(x["qty"]) == Decimal(t["qty_item"])

    async def friday(self, ws: str, day: date) -> None:
        self.weekly.append({k: self.n[k] for k in ("lines", "lines_alone", "lines_by_memory", "decisions")})
        if not self.memory:
            return
        desk = self.desk(day)
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT id FROM memory_rule WHERE workspace = %s AND status = 'proposta' ORDER BY id", (ws,))
            ids = [x["id"] for x in await cur.fetchall()]
        for i in ids:
            try:
                await desk.decide_rule(ws, i, "approva", "Responsabile simulato", "responsabile")
                self.n["rules_approved"] += 1
            except Refused:
                await desk.decide_rule(ws, i, "respingi", "Responsabile simulato", "responsabile")

    async def close(self, ws: str) -> dict[str, Any]:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT coalesce(sum(recovered), 0) AS n FROM run WHERE workspace = %s", (ws,))
            self.n["recovered"] = int((await cur.fetchone())["n"])
            cur = await conn.execute(
                "SELECT count(*) - count(DISTINCT (run_id, kind)) AS n FROM outbox WHERE workspace = %s AND kind = 'preventivo'",
                (ws,),
            )
            self.n["duplicates"] = int((await cur.fetchone())["n"])
            ok, entries, _ = await db.verify_audit(conn, ws)
        weeks = []
        prev = dict.fromkeys(self.weekly[0], 0) if self.weekly else {}
        for w in self.weekly:
            d = {k: w[k] - prev[k] for k in w}
            weeks.append({**d, "alone_rate": round(d["lines_alone"] / d["lines"], 4)})
            prev = w
        return {
            **self.n,
            "lines_alone_rate": round(self.n["lines_alone"] / self.n["lines"], 4),
            "audit_entries": entries,
            "audit_intact": ok,
            "wrong_lines": self.wrong,
            "weeks": weeks,
        }


async def amain() -> dict[str, Any]:
    cat = default_catalogue()
    mails = month(cat)
    admin = db.dsn()
    name = f"qd_sim_{os.getpid()}"
    url = re.sub(r"/[^/?]+(\?|$)", rf"/{name}\1", admin)
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{name}"')
    out: dict[str, Any] = {
        "workdays": DAYS,
        "assumptions": {
            "mails_per_day": PER_DAY,
            "share_of_mail_from_customers_with_habits": 0.4,
            "crash_probability_per_drain": CRASH,
            "resent_mail": TWICE,
        },
    }
    try:
        # commits need not reach the disk here: what dies in this simulation is the application, not Postgres
        pool = db.make_pool(url + ("&" if "?" in url else "?") + "options=-csynchronous_commit%3Doff", size=6)
        await pool.open()
        await db.migrate(pool, cat)
        for memory, key in ((True, "with_memory"), (False, "without_memory")):
            t0 = time.perf_counter()
            sim = Month(pool, cat, memory)
            ws = await sim.desk(FIRST).new_demo()
            await sim.run(ws, mails)
            out[key] = await sim.close(ws)
            print(
                key,
                f"{time.perf_counter() - t0:.0f} s",
                json.dumps({k: v for k, v in out[key].items() if k != "weeks"}),
                flush=True,
            )
        await pool.close()
    finally:
        with psycopg.connect(admin, autocommit=True) as c:
            c.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    out = db.run(amain())
    if args.check:
        same = json.loads(OUT.read_text(encoding="utf-8")) == json.loads(json.dumps(out))
        print("matches docs/simulation.json" if same else "DIFFERS from docs/simulation.json")
        raise SystemExit(0 if same else 1)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
