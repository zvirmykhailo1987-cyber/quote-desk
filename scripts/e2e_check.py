# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""End to end against real processes: the web server (kept alive, then killed and restarted), the MCP server over stdio,
the command line.

    python scripts/e2e_check.py                                   # starts its own server, kills it, restarts it
    python scripts/e2e_check.py --url http://127.0.0.1:8282 --container quote-desk-web    # the container, with docker kill

Writes evals/results/e2e.json, or e2e-container.json with --container.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
ENV = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "QUOTEDESK_TODAY": "2026-11-24", "QUOTEDESK_LEASE_SECONDS": "3", "QUOTEDESK_DEMO_PER_IP": "500",
       "QUOTEDESK_POST_PER_IP": "5000", "QUOTEDESK_MAX_RUNS": "200"}  # fmt: skip
results: list[dict[str, Any]] = []
REQUEST = (
    "Buongiorno, preventivo per:\n- 500 viti TE M8x35 8.8 zincate\n- 400 rondelle piane M8\n- 10 cuscinetti 6204 2RS\nGrazie"
)


def check(name: str, ok: bool, info: str = "") -> bool:
    results.append({"check": name, "ok": bool(ok), "info": info})
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({info})" if info else ""), flush=True)
    return ok


class Visitor:
    def __init__(self, base: str) -> None:
        self.c = httpx.Client(base_url=base, timeout=30)
        self.c.get("/")
        r = self.post("/prova")
        assert r.status_code == 303, r.text[:300]

    def post(self, url: str, **data: str) -> httpx.Response:
        if url.endswith("/decisione") and "pagina" not in data:
            data["pagina"] = self.api(url.split("/")[2]).get("pagina", "")
        return self.c.post(url, data={**data, "csrf": self.c.cookies.get("qd_csrf", "")})

    def send(self, text: str, subject: str = "Richiesta preventivo") -> str:
        r = self.post("/richieste", testo=text, mittente="C001", oggetto=subject)
        return r.headers["location"].partition("?")[0].rsplit("/", 1)[1]

    def api(self, run_id: str) -> dict[str, Any]:
        data: dict[str, Any] = self.c.get(f"/api/richieste/{run_id}").json()
        return data

    def wait(self, run_id: str, seconds: float = 30) -> dict[str, Any]:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                d = self.api(run_id)
                if d["stato"] not in ("in_coda", "in_corso"):
                    return d
            except httpx.TransportError:
                pass
            time.sleep(0.1)
        return self.api(run_id)

    def decide(self, run_id: str, action: str, **kw: str) -> dict[str, Any]:
        h = (self.api(run_id).get("offerta") or {}).get("hash", "")
        self.post(f"/richieste/{run_id}/decisione", azione=action, bozza=h, **kw)
        return self.wait(run_id)


def circle(base: str) -> None:
    v = Visitor(base)
    run_id = v.send(REQUEST)
    seen: list[str] = []
    with v.c.stream("GET", f"/richieste/{run_id}/flusso") as s:
        for line in s.iter_lines():
            if line.startswith('data: {"nodo"'):
                seen.append(json.loads(line[6:])["nodo"])
            if line.startswith("event: fine"):
                break
    check(
        "the event stream shows the nodes of a run as they happen",
        {"ingresso", "leggi_regole", "cerca", "calcola", "bozza"} <= set(seen),
        f"{len(seen)} events",
    )
    d = v.wait(run_id)
    check(
        "ambiguous line stops the run for a person",
        d["stato"] == "da_approvare" and [x["status"] for x in d["righe"]] == ["ok", "ambiguous", "ok"],
    )
    r = v.post(f"/richieste/{run_id}/decisione", azione="approva", bozza=d["offerta"]["hash"])
    check(
        "approval with an open line is refused", "decidere" in r.headers["location"] and v.api(run_id)["stato"] == "da_approvare"
    )
    d = v.decide(run_id, "chiedi")
    check("the approved question waits for the customer", d["stato"] == "attesa_cliente")
    d = v.decide(run_id, "risposta", testo="zincate, grazie")
    check("the answer settles the line", d["righe"][1]["sku"] == "RON-08-Z" and d["stato"] == "da_approvare")
    d = v.decide(run_id, "approva")
    check(
        "approval puts one numbered quote in the demo outbox",
        d["stato"] == "inviato" and d["esito"]["number"].startswith("PRV-2026-"),
        d["esito"]["number"],
    )
    pdf = v.c.get(f"/posta/{d['esito']['id']}/offerta.pdf")
    check("the PDF opens", pdf.content.startswith(b"%PDF") and len(pdf.content) > 10_000, f"{len(pdf.content)} bytes")
    other = Visitor(base)
    check(
        "another visitor sees nothing of it",
        other.c.get(f"/richieste/{run_id}").status_code == 404 and other.c.get(f"/posta/{d['esito']['id']}").status_code == 404,
    )
    again = v.post("/richieste", testo=REQUEST, mittente="C001", oggetto="Richiesta preventivo")
    check(
        "the same message again is the same run", run_id in again.headers["location"] and "duplicato" in again.headers["location"]
    )
    part = v.send("Preventivo per:\n- 10 cuscinetti 6204 2RS\nuna cassetta attrezzi completa\n", "Offerta")
    d = v.wait(part)
    held = [x["ready"] for x in d["righe"]]
    v.post(f"/richieste/{part}/decisione", azione="approva", bozza=d["offerta"]["hash"])
    before = v.api(part)["stato"]
    d = v.decide(part, "correggi", **{f"parte_{u['id']}": "non_cambia" for u in d["parti"]})
    released = any(x["ready"] for x in d["righe"])
    check(
        "a part nobody understood holds the line until a person has read it",
        held[0] is False and before == "da_approvare" and released,
        f"{held} then {[x['ready'] for x in d['righe']]}",
    )
    fix = v.send("200 viti TE M8x20 inox A2\n100 dadi M8 inox A2\nCorreggo: le viti sono 300, non 200.\n", "Richiesta offerta")
    rows = {x["sku"]: x["ready"] for x in v.wait(fix)["righe"]}
    check("a correcting sentence holds the lines", rows.get("VTE-08020-A2") is False and rows.get("DAD-08-A2") is False)
    d = v.api(fix)
    stale = d["pagina"]
    v.decide(fix, "correggi", **{f"parte_{u['id']}": "non_cambia" for u in d["parti"]})
    waved = any(x["ready"] for x in v.api(fix)["righe"])
    d = v.decide(fix, "correggi", quantita_1="300", tieni_2="si")
    r = v.post(
        f"/richieste/{fix}/decisione",
        azione="approva",
        bozza=d["offerta"]["hash"],
        pagina=stale,
        **{f"parte_{u['id']}": "letta" for u in d["parti"]},
    )
    refused = v.api(fix)["stato"] == "da_approvare" and "pagina" in r.headers["location"]
    check("a correction cannot be waved through, and a stale page decides nothing", not waved and refused)
    d = v.decide(fix, "approva", **{f"parte_{u['id']}": "letta" for u in v.api(fix)["parti"]})
    check("decided line by line, and each part acknowledged, it goes out", d["stato"] == "inviato")
    closed = v.send("Confermiamo l'ordine come da vostra offerta: 10 cuscinetti 6204 2RS", "Ordine")
    before = v.wait(closed)["stato"]
    v.post(f"/richieste/{closed}/riapri")
    check("a message closed as an order can be reopened", (before, v.wait(closed)["stato"]) == ("chiuso", "da_approvare"))
    pages = [
        "/richieste",
        "/richieste/nuova",
        f"/richieste/{run_id}",
        "/posta",
        "/memoria",
        "/catalogo",
        "/catalogo?q=cuscineti+6204",
        "/catalogo/VTE-08035-8Z",
        "/qualita",
        "/registro",
        "/stato",
    ]
    bad = []
    for p in pages:
        x = v.c.get(p)
        if (
            x.status_code != 200
            or "script-src 'none'" not in x.headers.get("content-security-policy", "")
            or "<script" in x.text
            or re.search(r"https?://(?!www\.w3\.org)", x.text)
        ):
            bad.append(f"{p}:{x.status_code}")
    check(f"{len(pages)} pages answer with CSP, no script, no third-party address", not bad, ", ".join(bad))
    check("audit chain shown intact", "Catena integra" in v.c.get("/registro").text)
    seeded = [x["stato"] for x in v.c.get("/api/richieste").json()]
    check("a new workspace is seeded and nothing failed", len(seeded) >= 10 and "errore" not in seeded, f"{len(seeded)} runs")

    def hit(i: int) -> float:
        t0 = time.perf_counter()
        assert pool.get(pages[i % len(pages)]).status_code == 200
        return (time.perf_counter() - t0) * 1000

    pool = httpx.Client(base_url=base, timeout=60, cookies=v.c.cookies, limits=httpx.Limits(max_connections=12))
    t0 = time.perf_counter()
    with ThreadPoolExecutor(12) as ex:
        ms = sorted(ex.map(hit, range(300)))
    wall = time.perf_counter() - t0
    check(
        "load: 300 pages, 12 at a time, all 200",
        len(ms) == 300,
        f"p50 {statistics.median(ms):.0f} ms, p95 {ms[int(len(ms) * 0.95)]:.0f} ms, {300 / wall:.0f} req/s",
    )
    t0 = time.perf_counter()
    ids = [v.send(REQUEST.replace("\n- 10", "\n" * (i + 2) + "- 10")) for i in range(20)]
    done = [v.wait(i, 60)["stato"] for i in ids]
    check("20 requests at once, all processed", done == ["da_approvare"] * 20, f"{time.perf_counter() - t0:.1f} s for all")


def killed(base: str, kill: Any, start: Any) -> None:
    """Kill the server while runs are moving, start it again, and nothing is lost or done twice."""
    v = Visitor(base)
    time.sleep(1)
    waiting = v.send(REQUEST, "Richiesta offerta")
    h = v.wait(waiting)["offerta"]["hash"]
    ids: list[str] = []
    stop = threading.Event()

    def feed() -> None:
        i = 0
        while not stop.is_set() and i < 25:
            try:
                ids.append(v.send(REQUEST.replace("\n- 10", "\n" * (i + 2) + "- 10")))
            except httpx.TransportError:
                return
            i += 1

    t = threading.Thread(target=feed)
    t.start()
    time.sleep(0.8)
    kill()
    stop.set()
    t.join()
    start()
    end = time.monotonic() + 60
    states: list[str] = []
    while time.monotonic() < end:
        states = [x["stato"] for x in v.c.get("/api/richieste").json()]
        if not any(s in ("in_coda", "in_corso") for s in states):
            break
        time.sleep(0.3)
    data = [v.api(i) for i in ids]
    moved = sum(d["riprese"] for d in data)
    check(
        "server killed while working: every accepted message finished after the restart",
        bool(ids) and all(d["stato"] == "da_approvare" for d in data),
        f"{len(ids)} messages, {moved} taken over mid-run",
    )
    check("the totals are those of an undisturbed run", len({d["offerta"]["totals"]["total"] for d in data}) == 1)
    check(
        "a run waiting for a person is still waiting on the same draft",
        v.api(waiting)["stato"] == "da_approvare" and v.api(waiting)["offerta"]["hash"] == h,
    )
    d = v.decide(waiting, "correggi", articolo_2="RON-08-Z")
    d = v.decide(waiting, "approva")
    check("and can be approved after the restart", d["stato"] == "inviato", d["stato"])


async def mcp() -> None:
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    params = StdioServerParameters(command=sys.executable, args=["-m", "quotedesk.mcp_server"], env=ENV, cwd=str(ROOT))
    async with stdio_client(params) as (read, write), ClientSession(read, write) as s:
        await s.initialize()
        tools = sorted(t.name for t in (await s.list_tools()).tools)
        check(
            "MCP lists four read-only tools, none that approves or sends",
            tools == ["item", "match_line", "price_line", "read_request"],
            ", ".join(tools),
        )
        out = json.loads((await s.call_tool("read_request", {"text": REQUEST})).content[0].text)
        check("MCP reads a request", [x["qty"] for x in out["lines"]] == ["500", "400", "10"])
        out = json.loads((await s.call_tool("match_line", {"text": "rondelle M8"})).content[0].text)
        check("MCP does not choose an ambiguous line", out["status"] == "ambiguous" and out["sku"] is None)
        out = json.loads(
            (await s.call_tool("price_line", {"sku": "VTE-08035-8Z", "quantity": "500", "customer_id": "C001"})).content[0].text
        )
        check("MCP prices by code", out["line"]["total"] == "57.02", out["line"]["total"])


def cli() -> None:
    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "quotedesk.cli", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=ENV,
            cwd=ROOT,
            timeout=120,
            check=False,
        )

    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "m.eml"
        f.write_text(
            "From: Giulia <giulia.rossetto@officine-brenta.example>\nSubject: Richiesta preventivo\nMessage-ID: <e2e@x>\nContent-Type: text/plain; charset=utf-8\n\n"
            + REQUEST,
            encoding="utf-8",
        )
        check("CLI read", "rondelle piane M8" in run("read", str(f)).stdout)
        check(
            "CLI match says when it does not know",
            run("match", "rondelle M8").returncode == 2 and run("match", "cuscinetti 6204 2RS").returncode == 0,
        )
        check("CLI price", "57.02" in run("price", "VTE-08035-8Z", "500", "--customer", "C001").stdout)
        check("CLI migrate", run("migrate").returncode == 0)
        a, b = run("ingest", str(f)), run("ingest", str(f))
        check("CLI ingest is idempotent", "da_approvare" in a.stdout and "already received" in b.stdout)
        check("CLI audit", "intact" in run("audit").stdout)


def wait_up(base: str, seconds: float = 40) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if httpx.get(f"{base}/health", timeout=2).status_code == 200:
                return True
        except httpx.TransportError:
            pass
        time.sleep(0.2)
    return False


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8182")
    ap.add_argument("--container", help="name of the running web container")
    args = ap.parse_args()
    base = args.url.rstrip("/")
    proc: list[subprocess.Popen[bytes]] = []

    def start() -> None:
        if args.container:
            subprocess.run(["docker", "start", args.container], check=True, capture_output=True)
        else:
            port = base.rsplit(":", 1)[1]
            proc.append(
                subprocess.Popen(
                    [sys.executable, "-m", "quotedesk.web", "--port", port], env=ENV, cwd=ROOT, stdout=subprocess.DEVNULL
                )
            )
        assert wait_up(base), "the server did not start"

    def kill() -> None:
        if args.container:
            subprocess.run(["docker", "kill", "-s", "KILL", args.container], check=True, capture_output=True)
        else:
            proc[-1].kill()
            proc[-1].wait()

    try:
        if args.container:
            assert wait_up(base)
        else:
            start()
        circle(base)
        killed(base, kill, start)
        if not args.container:
            asyncio.run(mcp())
            cli()
        else:
            who = subprocess.run(
                ["docker", "exec", args.container, "id", "-u"], capture_output=True, text=True, check=False
            ).stdout.strip()
            ro = subprocess.run(
                ["docker", "exec", args.container, "sh", "-c", "touch /app/x 2>&1 || true"],
                capture_output=True,
                text=True,
                check=False,
            ).stdout
            check("container runs as uid 10001 on a read-only file system", who == "10001" and "Read-only" in ro, f"uid {who}")
    finally:
        for p in proc:
            p.kill()
    name = "e2e-container.json" if args.container else "e2e.json"
    out = {
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "target": "container" if args.container else "local process",
        "all_ok": all(r["ok"] for r in results),
        "checks": results,
    }
    (ROOT / "evals" / "results" / name).write_text(
        json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n"
    )
    print(f"{sum(r['ok'] for r in results)} of {len(results)} passed")
    raise SystemExit(0 if out["all_ok"] else 1)


if __name__ == "__main__":
    main()
