# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Command line.

python -m quotedesk.cli migrate                        create the schema, the checkpoint tables and the vectors
python -m quotedesk.cli read message.eml [--json]      what the rules read in a message (no database needed)
python -m quotedesk.cli match "viti TE M8x40 zincate"  search and decision for one line (no database needed)
python -m quotedesk.cli price VTE-08035-8Z 500 --customer C001
python -m quotedesk.cli ingest message.eml             receive and process in the main workspace
python -m quotedesk.cli runs                           runs of the main workspace
python -m quotedesk.cli recover                        finish runs left behind by a dead process
python -m quotedesk.cli audit                          verify the hash chain
python -m quotedesk.cli user add NAME --role responsabile
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

from quotedesk import accounts, pricing
from quotedesk.catalogue import default_catalogue
from quotedesk.db import audit_head, make_pool, migrate, run, verify_audit
from quotedesk.desk import Desk, Settings
from quotedesk.mailparse import parse
from quotedesk.matching import Matcher
from quotedesk.reader import check, read_rules
from quotedesk.retrieval import BM25, Hybrid, MemoryVectors
from quotedesk.textnorm import parse_number


def cmd_read(args: argparse.Namespace) -> int:
    mail = parse(Path(args.file).read_bytes(), received=date.today().isoformat())
    reading = read_rules(mail)
    feedback = check(mail, reading)
    if feedback:
        codes = {f["code"] for f in feedback}
        reading = read_rules(mail, older="older" in codes, weak="weak" in codes)
    if args.json:
        print(json.dumps(reading.as_dict(), ensure_ascii=False, indent=1))
        return 0
    print(f"{reading.kind}, from {mail.sender or '?'}, {len(reading.lines)} lines ({reading.mode})")
    for x in reading.lines:
        print(
            f"  {x.n:>2}  {x.qty or '?':>6} {x.unit or '-':<3} {x.full}  [mail line {', '.join(map(str, x.source))}]{' ' + ' '.join(x.flags) if x.flags else ''}"
        )
    for u in reading.unread:
        print(f"  not read: line {u['n']}: {u['text']} ({u['why']})")
    for w in reading.warnings:
        print(f"  ignored instruction: {w}")
    return 0


async def cmd_match(args: argparse.Namespace) -> int:
    cat = default_catalogue()
    m = await Matcher(cat, Hybrid(MemoryVectors(cat.items), BM25(cat.items))).match(args.text)
    print(f"{m.status}  {m.sku or '-'}  {m.reason}")
    for c in m.candidates:
        print(f"  {c.sku:<16} {c.desc}{'  differs: ' + ', '.join(c.wrong) if c.wrong else ''}")
    return 0 if m.status == "ok" else 2


def cmd_price(args: argparse.Namespace) -> int:
    cat = default_catalogue()
    item, qty = cat.by_sku.get(args.sku), parse_number(args.qty)
    customer = cat.customers.get(args.customer or "")
    if args.customer and customer is None:
        print("unknown customer", file=sys.stderr)
        return 1
    if item is None or qty is None:
        print("unknown item or quantity", file=sys.stderr)
        return 1
    try:
        line = pricing.price_line(1, item, qty, customer, date.today())
    except pricing.PricingError as exc:
        print(exc, file=sys.stderr)
        return 1
    t = pricing.totals([line], {item.sku: item}, customer, date.today())
    print(
        f"{item.sku}  {line.qty} {item.unit}  net {line.net}/{line.price_per}  total {line.total}  ({line.discount}% {line.tier}%)  {'; '.join(line.notes)}"
    )
    print(f"goods {t.goods}  handling {t.handling}  transport {t.transport}  VAT {t.vat}  total {t.total}")
    return 0


async def with_desk(fn: Any, args: argparse.Namespace) -> int:
    cat = default_catalogue()
    pool = make_pool(size=4)
    await pool.open(wait=True, timeout=15)
    try:
        await migrate(pool, cat)
        return int(await fn(Desk(pool, cat, Settings.from_env()), args))
    finally:
        await pool.close()


async def cmd_migrate(desk: Desk, args: argparse.Namespace) -> int:
    print("schema, checkpoint tables and", len(desk.cat.items), "vectors are in place")
    return 0


async def cmd_ingest(desk: Desk, args: argparse.Namespace) -> int:
    raw = await asyncio.to_thread(Path(args.file).read_bytes)
    run_id, new = await desk.ingest("main", raw, "cli", actor="riga di comando")
    await desk.drain()
    print(run_id, "new" if new else "already received", await desk.wait(run_id))
    return 0


async def cmd_runs(desk: Desk, args: argparse.Namespace) -> int:
    async with desk.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT r.id, r.status, e.subject FROM run r JOIN email e ON e.id = r.email_id WHERE r.workspace = 'main' ORDER BY r.created_at DESC LIMIT 50"
        )
        for r in await cur.fetchall():
            print(f"{r['id']}  {r['status']:<15} {r['subject']}")
    return 0


async def cmd_recover(desk: Desk, args: argparse.Namespace) -> int:
    print(await desk.drain(), "runs finished")
    return 0


async def cmd_audit(desk: Desk, args: argparse.Namespace) -> int:
    async with desk.pool.connection() as conn:
        ok, n, why = await verify_audit(conn, "main")
        head = await audit_head(conn, "main")
    print(f"{n} entries, {'chain intact' if ok else 'chain BROKEN: ' + why}; head {head or '-'}")
    return 0 if ok else 1


async def cmd_user(desk: Desk, args: argparse.Namespace) -> int:
    password = getpass.getpass("Password: ") if sys.stdin.isatty() else sys.stdin.readline().rstrip("\n")  # secret-scan: ignore (test fixture, not a secret)  # fmt: skip
    try:
        async with desk.pool.connection() as conn:
            await accounts.add(conn, args.name, args.role, password)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"user {args.name}, {args.role}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="quote-desk", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("read")
    p.add_argument("file")
    p.add_argument("--json", action="store_true")
    sub.add_parser("match").add_argument("text")
    p = sub.add_parser("price")
    p.add_argument("sku")
    p.add_argument("qty")
    p.add_argument("--customer")
    sub.add_parser("ingest").add_argument("file")
    for name in ("migrate", "runs", "recover", "audit"):
        sub.add_parser(name)
    p = sub.add_parser("user")
    p.add_argument("action", choices=["add"])
    p.add_argument("name")
    p.add_argument("--role", choices=accounts.ROLES, default="operatore")
    return ap


def execute(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "read":
        return cmd_read(args)
    if args.cmd == "price":
        return cmd_price(args)
    if args.cmd == "match":
        return int(run(cmd_match(args)))
    fn = {
        "migrate": cmd_migrate,
        "ingest": cmd_ingest,
        "runs": cmd_runs,
        "recover": cmd_recover,
        "audit": cmd_audit,
        "user": cmd_user,
    }[args.cmd]
    return int(run(with_desk(fn, args)))


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(execute(sys.argv[1:]))


if __name__ == "__main__":
    main()
