# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The console, in Italian: incoming requests, the live run of the graph, the decision, the demo outbox, memory, search,
measured quality, traces and the audit log.

    python -m quotedesk.web                 # http://127.0.0.1:8162

Demo mode (``QUOTEDESK_DEMO=1``, the default): no accounts; each visitor gets an isolated workspace that is deleted after
a few hours. Otherwise people sign in with accounts made by ``quote-desk user``. Pages run no script, except the page of a
run in progress: one self-hosted file, allowed by a per-response nonce, that only reads an event stream.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import time
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import psycopg
import uvicorn
from fastapi import FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from psycopg_pool import PoolTimeout
from starlette.exceptions import HTTPException as StarletteHTTPException

from quotedesk import __version__, accounts, demo, drafting, pricing, quote_pdf
from quotedesk import attrs as A
from quotedesk import matching as M
from quotedesk.account import confirmable, part_id
from quotedesk.catalogue import Catalogue, Item, default_catalogue
from quotedesk.db import dsn, form_key, loop_factory, make_pool, migrate, verify_audit
from quotedesk.desk import DONE, MOVING, STATUS_IT, Desk, Refused, Settings, fetch_run
from quotedesk.paths import HOME
from quotedesk.reader import MAX_REQUESTS
from quotedesk.runtime import GRAPH_OF, NODE_IT, PERMISSIONS
from quotedesk.vocab import fix_typos

HERE = Path(__file__).resolve().parent
MAX_BODY = 300_000
MAX_TEXT = 40_000
SID, CSRF = "qd_sid", "qd_csrf"
templates = Jinja2Templates(directory=str(HERE / "templates"))
LIVE_JS = (HERE / "static" / "live.js").read_bytes()
LIVE_SRI = "sha256-" + base64.b64encode(hashlib.sha256(LIVE_JS).digest()).decode()
CSS_VERSION = hashlib.sha256((HERE / "static" / "app.css").read_bytes()).hexdigest()[:10]
REASON_CHIP = {M.OK: "ok", M.AMBIGUOUS: "ask", M.CONFIRM: "ask", M.REPLACED: "ask", M.CONFLICT: "stop", M.NOT_FOUND: "stop"}
STATUS_CHIP = {
    "ricevuto": "new", "in_coda": "run", "in_corso": "run", "da_approvare": "ask", "attesa_cliente": "wait", "inviato": "ok", "rifiutato": "off", "chiuso": "off", "errore": "stop",
}  # fmt: skip
CLASS_IT = {
    "lista": "Elenco", "frase": "Frase", "tabella": "Tabella", "allegato": "Allegato CSV", "inoltrata": "Inoltrata", "risposta": "Risposta con citazione", "abbreviata": "Abbreviata", "refusi": "Refusi",
    "unita_miste": "Unità miste", "codici": "Codici", "intestazioni": "Sotto un titolo", "a_capo": "Descrizione su due righe", "ambigua": "Ambigua", "fuori_produzione": "Fuori produzione",
    "non_a_catalogo": "Non a catalogo", "contraddizione": "Codice contraddetto", "senza_quantita": "Senza quantità", "scaglioni": "Più quantità", "istruzioni_ostili": "Istruzioni ostili", "non_richiesta": "Non è una richiesta",
}  # fmt: skip
AUDIT_IT = {
    "messaggio.ricevuto": "Messaggio ricevuto", "lavorazione.avviata": "Lavorazione avviata", "lavorazione.riaperta": "Messaggio riaperto", "decisione.ricalcola": "Bozza ricalcolata", "lavorazione.errore": "Errore di lavorazione", "decisione.approva": "Offerta approvata",
    "decisione.correggi": "Righe corrette", "decisione.chiedi": "Domanda al cliente approvata", "decisione.rifiuta": "Richiesta rifiutata", "decisione.risposta": "Risposta del cliente",
    "decisione.chiudi": "Chiusa senza risposta", "posta.preventivo": "Offerta nella posta in uscita", "posta.domanda": "Domanda nella posta in uscita", "regola.proposta": "Regola proposta",
    "regola.approvata": "Regola approvata", "regola.respinta": "Regola respinta", "regola.revocata": "Regola revocata", "prova.creata": "Prova avviata", "ruolo.cambiato": "Ruolo cambiato",
}  # fmt: skip


# formatting -----------------------------------------------------------------------------------------------------------
def when(x: datetime) -> str:
    d = x.astimezone()
    return f"{d.day:02d}/{d.month:02d}/{d.year} {d.hour:02d}:{d.minute:02d}"


def pct(x: float | None, digits: int = 1) -> str:
    return "—" if x is None else f"{x * 100:.{digits}f}%".replace(".", ",")


def ms(x: float | None) -> str:
    if x is None:
        return "—"
    return f"{x:.1f} ms".replace(".", ",") if x < 10 else f"{x:.0f} ms" if x < 10_000 else f"{x / 1000:.1f} s".replace(".", ",")


templates.env.filters.update(
    when=when, pct=pct, ms=ms, eur=pricing.fmt_eur, qty=pricing.fmt_qty, unitprice=pricing.fmt_unit_price, itdate=drafting.it_date, shortdate=drafting.short_date,
    num=lambda x: f"{x:,}".replace(",", "."), cap=lambda s: s[:1].upper() + s[1:],
)  # fmt: skip
templates.env.globals.update(
    STATUS_IT=STATUS_IT, STATUS_CHIP=STATUS_CHIP, MATCH_IT=M.STATUS_IT, MATCH_CHIP=REASON_CHIP, NODE_IT=NODE_IT, UNIT_IT=drafting.UNIT_IT, ATTR_IT=A.ATTR_IT, FAMILY_IT=A.FAMILY_IT,
    AUDIT_IT=AUDIT_IT, CLASS_IT=CLASS_IT, version=__version__, css_version=CSS_VERSION, live_sri=LIVE_SRI,
)  # fmt: skip


class Limiter:
    """Sliding window per key, bounded memory."""

    def __init__(self, limit: int, window_s: float, max_keys: int = 10_000) -> None:
        self.limit, self.window, self.max_keys = limit, window_s, max_keys
        self.hits: OrderedDict[str, deque[float]] = OrderedDict()

    def allow(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        q = self.hits.pop(key, deque())
        while q and now - q[0] > self.window:
            q.popleft()
        ok = len(q) < self.limit
        if ok:
            q.append(now)
        self.hits[key] = q
        while len(self.hits) > self.max_keys:
            self.hits.popitem(last=False)
        return ok


@dataclass
class Who:
    workspace: str
    actor: str
    role: str
    demo: bool


class BodyLimit:
    """Refuse a body above the limit while it is being read, whatever Content-Length says."""

    def __init__(self, app: Any, limit: int = MAX_BODY) -> None:
        self.app, self.limit = app, limit

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        size = 0
        started = False

        async def counted() -> Any:
            nonlocal size
            message = await receive()
            size += len(message.get("body", b""))
            if size > self.limit:
                raise _TooLarge()
            return message

        async def watch(message: Any) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        length = dict(scope["headers"]).get(b"content-length", b"0")
        try:
            if length.isdigit() and int(length) > self.limit:
                raise _TooLarge()
            await self.app(scope, counted, watch)
        except _TooLarge:
            if not started:
                body = b"Il messaggio supera il limite di 300 kB."
                await send(
                    {
                        "type": "http.response.start",
                        "status": 413,
                        "headers": [
                            (b"content-type", b"text/plain; charset=utf-8"),
                            (b"content-length", str(len(body)).encode()),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})


class _TooLarge(StarletteHTTPException):
    """An HTTP exception, so the form parser passes it on instead of calling it a malformed body."""

    def __init__(self) -> None:
        super().__init__(413, "Il messaggio supera il limite di 300 kB.")


# the graph as stations ------------------------------------------------------------------------------------------------
STAGES: list[tuple[str, list[str]]] = [
    ("Ingresso", ["ingresso"]), ("Lettore", ["leggi_regole", "conta", "leggi_modello", "verifica_citazioni"]), ("Prezzatore", ["cerca", "contraddizioni", "calcola", "verifica_totali"]),
    ("Bozza", ["bozza"]), ("Persona", ["approvazione", "correggi", "domanda", "attesa_cliente", "risposta_cliente"]), ("Uscita", ["invio", "chiudi"]),
]  # fmt: skip


def stations(events: list[dict[str, Any]], status: str) -> list[dict[str, Any]]:
    """Per node: visits, total time and state, for the strip at the top of a run."""
    seen: dict[str, dict[str, Any]] = {}
    for e in events:
        if e["type"] not in ("inizio", "fine", "errore"):
            continue
        s = seen.setdefault(e["node"], {"visits": 0, "ms": 0.0, "state": ""})
        if e["type"] == "inizio":
            s["visits"] += 1
            s["state"] = "run"
        else:
            s["ms"] += e["ms"] or 0.0
            s["state"] = "done" if e["type"] == "fine" else "err"
    waiting = {"da_approvare": "approvazione", "attesa_cliente": "attesa_cliente"}.get(status)
    out = []
    for title, nodes in STAGES:
        rows = []
        for n in nodes:
            s = dict(seen.get(n, {"visits": 0, "ms": 0.0, "state": ""}))
            if n == waiting:
                s["state"] = "wait"
            elif s["state"] == "run" and status not in MOVING:
                s["state"] = "done"
            rows.append({"id": n, "name": NODE_IT[n], **s})
        out.append({"title": title, "nodes": rows, "person": title == "Persona"})
    return out


def waterfall(events: list[dict[str, Any]], width: int = 900) -> dict[str, Any] | None:
    """Geometry of the last working stretch: one bar per node visit on a time axis in ms."""
    spans: list[dict[str, Any]] = []
    stretch: list[dict[str, Any]] = []
    for e in events:
        if e["type"] == "stato":
            if stretch:
                spans = stretch
            stretch = []
        elif e["type"] in ("fine", "errore") and e["ms"] is not None:
            stretch.append({"node": e["node"], "start": 0.0, "ms": e["ms"], "err": e["type"] == "errore"})
    spans = stretch or spans
    if not spans:
        return None
    clock = 0.0
    for s in spans:  # one after the other: working time only, without the pauses between checkpoints
        s["start"], clock = clock, clock + s["ms"]
    total = max(clock, 1.0)
    step = next(
        s for s in (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10_000, 30_000, 60_000) if total / s <= 6 or s == 60_000
    )
    hi = math.ceil(total / step) * step
    left, right, row = 150, 70, 26
    plot = width - left - right
    bars = [
        {
            "y": 8 + i * row,
            "x": round(left + plot * s["start"] / hi, 1),
            "w": round(max(2.0, plot * s["ms"] / hi), 1),
            "name": NODE_IT[s["node"]],
            "ms": s["ms"],
            "err": s["err"],
        }
        for i, s in enumerate(spans)
    ]
    ticks = [{"x": round(left + plot * v / hi, 1), "v": v} for v in range(0, hi + 1, step)]
    return {
        "w": width,
        "h": 8 + len(spans) * row + 30,
        "bars": bars,
        "ticks": ticks,
        "left": left,
        "base": 8 + len(spans) * row + 2,
    }


def mail_view(parsed: dict[str, Any], view: dict[str, Any]) -> list[dict[str, Any]]:
    """The message line by line, with the request lines that come from each and the ones nobody could read."""
    tags: dict[int, list[int]] = {}
    for x in (view.get("reading") or {}).get("lines", []):
        for n in x["source"]:
            tags.setdefault(n, []).append(x["n"])
    unread = {u["n"] for u in (view.get("reading") or {}).get("unread", [])}
    hostile = {int(m[1]) for w in (view.get("reading") or {}).get("warnings", []) if (m := re.match(r"riga (\d+):", w))}
    out = []
    for x in parsed["lines"]:
        out.append({**x, "tags": tags.get(x["n"], []), "unread": x["n"] in unread, "hostile": x["n"] in hostile})
    while out and not out[-1]["text"].strip():
        out.pop()
    return out


def load_json(*parts: str) -> dict[str, Any] | None:
    path = HOME.joinpath(*parts)
    try:
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data


# the application ------------------------------------------------------------------------------------------------------
def create_app(desk: Desk | None = None, catalogue: Catalogue | None = None) -> FastAPI:
    cat = catalogue or default_catalogue()
    is_demo = os.environ.get("QUOTEDESK_DEMO", "1") == "1"
    secure = os.environ.get("QUOTEDESK_COOKIE_SECURE", "0" if is_demo and not os.environ.get("QUOTEDESK_PUBLIC") else "1") == "1"
    max_demo = int(os.environ.get("QUOTEDESK_MAX_DEMO", "300"))
    max_runs = int(os.environ.get("QUOTEDESK_MAX_RUNS", "40"))
    new_demo_limit = Limiter(int(os.environ.get("QUOTEDESK_DEMO_PER_IP", "20")), 3600)
    post_limit = Limiter(int(os.environ.get("QUOTEDESK_POST_PER_IP", "120")), 600)
    search_limit = Limiter(240, 60)
    login_limit = Limiter(10, 900)
    streams: dict[str, int] = {}
    owned = desk is None
    state: dict[str, Any] = {"desk": desk, "seeding": set()}

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if owned:
            pool = make_pool(size=16)
            await pool.open()
            for attempt in range(20):
                try:
                    await migrate(pool, cat)
                    break
                except (psycopg.OperationalError, PoolTimeout):
                    if attempt == 19:
                        raise
                    await asyncio.sleep(1)
            model = None
            if os.environ.get("QUOTEDESK_MODEL") == "1" and not is_demo:
                from quotedesk.llm import ModelReader

                model = ModelReader()
            state["desk"] = Desk(pool, cat, Settings.from_env(), model=model)
            await state["desk"].start()
            state["key"] = await form_key(pool)
        yield
        if owned:
            await state["desk"].stop()
            await state["desk"].pool.close()

    app = FastAPI(title="quote-desk", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
    app.add_middleware(BodyLimit)

    state["key"] = secrets.token_bytes(32)  # signs form tokens and our own redirect messages; the database's own once it is open

    def d() -> Desk:
        desk_: Desk = state["desk"]
        return desk_

    def ip(request: Request) -> str:
        return request.client.host if request.client else "?"

    @app.middleware("http")
    async def headers(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        request.state.nonce = ""
        resp = await call_next(request)
        nonce = request.state.nonce
        script = f"'nonce-{nonce}'" if nonce else "'none'"
        resp.headers["Content-Security-Policy"] = (
            f"default-src 'none'; style-src 'self'; img-src 'self' data:; font-src 'self'; script-src {script}; connect-src 'self'; "
            "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        )
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if not request.url.path.startswith("/static"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    # --- who is asking ------------------------------------------------------------------------------------------------
    async def who(request: Request) -> Who | None:
        sid = request.cookies.get(SID, "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{32,80}", sid):
            return None
        if is_demo:
            ws = "demo-" + sid
            async with d().pool.connection() as conn:
                cur = await conn.execute(
                    "UPDATE workspace SET last_seen = now() WHERE id = %s AND kind = 'demo' RETURNING role", (ws,)
                )
                row = await cur.fetchone()
            return Who(ws, "Visitatore della prova", row["role"], True) if row else None
        async with d().pool.connection() as conn:
            user = await accounts.by_token(conn, sid)
        return Who("main", user["name"], user["role"], False) if user else None

    async def need(request: Request) -> Who:
        me = await who(request)
        if me is None:
            raise HTTPException(401)
        return me

    def sign(*parts: str) -> str:
        return hmac.new(state["key"], "|".join(parts).encode(), "sha256").hexdigest()[:32]

    def new_csrf(sid: str) -> str:
        """Bound to the session: a token of one session, or an invented pair of cookie and field, is worth nothing in another."""
        nonce = secrets.token_urlsafe(12)
        return f"{nonce}.{sign('csrf', sid, nonce)}"

    def csrf_fits(token: str, sid: str) -> bool:
        nonce, _, mac = token.partition(".")
        return bool(nonce) and hmac.compare_digest(mac.encode(), sign("csrf", sid, nonce).encode())

    def csrf_of(request: Request) -> str:
        c, sid = request.cookies.get(CSRF, ""), request.cookies.get(SID, "")
        return c if csrf_fits(c, sid) else new_csrf(sid)

    def enter(resp: Response, sid: str) -> Response:
        resp.set_cookie(SID, sid, httponly=True, samesite="lax", secure=secure, max_age=12 * 3600, path="/")
        resp.set_cookie(CSRF, new_csrf(sid), httponly=True, samesite="strict", secure=secure, path="/")
        return resp

    def said(request: Request) -> str:
        """A message of ours carried by a redirect. Text somebody else put into a link is not shown."""
        text = request.query_params.get("errore", "")[:300]
        return text if hmac.compare_digest(request.query_params.get("firma", "").encode(), sign("errore", text).encode()) else ""

    def check_csrf(request: Request, token: str) -> None:
        cookie = request.cookies.get(CSRF, "")
        if (
            not cookie
            or not hmac.compare_digest(cookie.encode(), token.encode())
            or not csrf_fits(token, request.cookies.get(SID, ""))
        ):
            raise HTTPException(403, "La pagina è scaduta: ricaricarla e riprovare.")
        if not post_limit.allow(ip(request)):
            raise HTTPException(429, "Troppe operazioni in poco tempo. Riprovare tra qualche minuto.")

    def page(request: Request, name: str, me: Who | None = None, status: int = 200, **ctx: Any) -> HTMLResponse:
        token = csrf_of(request)
        resp = templates.TemplateResponse(
            request,
            name,
            {
                "path": request.url.path,
                "me": me,
                "demo": is_demo,
                "csrf": token,
                "nonce": request.state.nonce,
                "company": drafting.COMPANY,
                **ctx,
            },
            status_code=status,
        )
        if request.cookies.get(CSRF) != token:
            resp.set_cookie(CSRF, token, httponly=True, samesite="strict", secure=secure, path="/")
        return resp

    def back(url: str, **q: str) -> RedirectResponse:
        if "errore" in q:
            q["errore"] = q["errore"][:300]
            q["firma"] = sign("errore", q["errore"])
        return RedirectResponse(url + ("?" + urlencode(q) if q else ""), status_code=303)

    # --- errors -------------------------------------------------------------------------------------------------------
    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        if exc.status_code == 401 and not request.url.path.startswith("/api/"):
            return back("/")
        text = {404: "Qui non c'è nessuna pagina.", 405: "Operazione non prevista.", 401: "Serve una sessione."}.get(
            exc.status_code
        )
        message = (
            exc.detail
            if exc.detail and exc.detail not in ("Not Found", "Method Not Allowed", "Unauthorized")
            else text or "Richiesta non valida."
        )
        if request.url.path.startswith("/api/") or request.url.path.endswith("/flusso"):
            return JSONResponse({"errore": message}, status_code=exc.status_code)
        return page(request, "errore.html", None, exc.status_code, code=exc.status_code, message=message)

    @app.exception_handler(RequestValidationError)
    async def bad_input(request: Request, exc: RequestValidationError) -> Response:
        if request.url.path.startswith("/api/"):
            return JSONResponse({"errore": "parametro non valido"}, status_code=400)
        return page(request, "errore.html", None, 400, code=400, message="I dati inviati non sono validi.")

    async def db_down(request: Request, exc: Exception) -> Response:
        if request.url.path.startswith("/api/") or request.url.path == "/health":
            return JSONResponse({"errore": "database non raggiungibile"}, status_code=503)
        return page(
            request,
            "errore.html",
            None,
            503,
            code=503,
            message="Il database non risponde. Le lavorazioni riprenderanno da sole dall'ultimo passo salvato.",
        )

    async def bad_data(request: Request, exc: Exception) -> Response:  # NUL bytes and the like: Postgres refuses them
        return await bad_input(request, RequestValidationError([]))

    app.add_exception_handler(psycopg.DataError, bad_data)
    app.add_exception_handler(psycopg.OperationalError, db_down)
    app.add_exception_handler(PoolTimeout, db_down)

    # --- entrance -----------------------------------------------------------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    async def home(request: Request) -> Response:
        me = await who(request)
        if me:
            return back("/richieste")
        if not is_demo:
            return back("/accesso")
        return page(
            request,
            "inizio.html",
            first=load_json("evals", "blind-2", "first_run", "holdout.json"),
            after=load_json("evals", "results", "blind-2-after.json"),
            n_items=len(cat.items),
            sim=load_json("docs", "simulation.json"),
        )

    @app.post("/prova")
    async def start_demo(request: Request, csrf: str = Form("")) -> Response:
        if not is_demo:
            raise HTTPException(404)
        check_csrf(request, csrf)
        if not new_demo_limit.allow(ip(request)):
            raise HTTPException(429, "Troppe prove avviate da questo indirizzo. Riprovare più tardi.")
        async with d().pool.connection() as conn:
            cur = await conn.execute("SELECT count(*) AS n FROM workspace WHERE kind = 'demo'")
            n = await cur.fetchone()
        if n and n["n"] >= max_demo:
            raise HTTPException(503, "Troppe prove aperte in questo momento. Riprovare più tardi.")
        ws = await d().new_demo()
        task = asyncio.create_task(_seed(ws))
        state["seeding"].add(task)
        task.add_done_callback(state["seeding"].discard)
        return enter(back("/richieste"), ws.removeprefix("demo-"))

    async def _seed(ws: str) -> None:
        try:
            await demo.seed(d(), ws)
        except (psycopg.Error, PoolTimeout):  # the visitor can still paste a message of his own
            return

    @app.post("/prova/termina")
    async def end_demo(request: Request, csrf: str = Form("")) -> Response:
        me = await need(request)
        check_csrf(request, csrf)
        if me.demo:
            await d().drop_demo(me.workspace)
        resp = back("/")
        resp.delete_cookie(SID, path="/")
        return resp

    @app.post("/ruolo")
    async def set_role(request: Request, role: str = Form(""), csrf: str = Form("")) -> Response:
        me = await need(request)
        check_csrf(request, csrf)
        if not me.demo or role not in ("operatore", "responsabile"):
            raise HTTPException(403, "Il ruolo si cambia solo nella prova.")
        async with d().pool.connection() as conn, conn.transaction():
            await conn.execute("UPDATE workspace SET role = %s WHERE id = %s", (role, me.workspace))
            from quotedesk.db import audit

            await audit(conn, me.workspace, me.actor, "ruolo.cambiato", "", {"ruolo": role})
        ref = request.headers.get("referer", "")
        path = re.sub(r"^https?://[^/]+", "", ref).partition("?")[0]
        return back(path if re.fullmatch(r"/[a-z/0-9-]*", path) else "/richieste")

    @app.get("/accesso", response_class=HTMLResponse)
    async def login_page(request: Request, errore: str = "") -> Response:
        if is_demo:
            return back("/")
        return page(request, "accesso.html", error=bool(said(request)))

    @app.post("/accesso")
    async def login(request: Request, name: str = Form(""), password: str = Form(""), csrf: str = Form("")) -> Response:
        if is_demo:
            raise HTTPException(404)
        check_csrf(request, csrf)
        if not login_limit.allow(ip(request)):
            raise HTTPException(429, "Troppi tentativi di accesso. Riprovare tra qualche minuto.")
        async with d().pool.connection() as conn:
            token = await accounts.login(conn, name[:80], password[:200])
        if not token:
            return back("/accesso", errore="1")
        return enter(back("/richieste"), token)

    @app.post("/esci")
    async def logout(request: Request, csrf: str = Form("")) -> Response:
        await need(request)
        check_csrf(request, csrf)
        async with d().pool.connection() as conn:
            await accounts.logout(conn, request.cookies.get(SID, ""))
        resp = back("/")
        resp.delete_cookie(SID, path="/")
        return resp

    # --- requests -----------------------------------------------------------------------------------------------------
    @app.get("/richieste", response_class=HTMLResponse)
    async def inbox(request: Request, stato: str = "", avviso: str = "") -> Response:
        me = await need(request)
        async with d().pool.connection() as conn:
            cur = await conn.execute(
                "SELECT r.id, r.status, r.view, r.created_at, r.updated_at, r.error, e.sender, e.subject, e.sent_on, e.customer_id, e.parsed->>'sender_name' AS sender_name "
                "FROM run r JOIN email e ON e.id = r.email_id WHERE r.workspace = %s ORDER BY r.created_at DESC LIMIT 200",
                (me.workspace,),
            )
            rows = [_row(r) for r in await cur.fetchall()]
        counts = {s: sum(1 for r in rows if r["status"] == s) for s in STATUS_IT}
        lines = [m for r in rows for m in r["matches"]]
        alone = sum(1 for m in lines if m["ready"] and not m["person"])
        moving = any(r["status"] in MOVING for r in rows) or not rows
        shown = [r for r in rows if not stato or r["status"] == stato]
        return page(request, "richieste.html", me, rows=shown, counts=counts, total=len(rows), stato=stato if stato in STATUS_IT else "", moving=moving, n_lines=len(lines), alone=alone,
                    notice={"duplicato": "Questo messaggio era già stato ricevuto: è la stessa lavorazione."}.get(avviso, ""))  # fmt: skip

    def _row(r: dict[str, Any]) -> dict[str, Any]:
        v = r["view"] or {}
        q = v.get("quote") or {}
        matches = list((v.get("matches") or {}).values())
        c = cat.customers.get(v.get("customer_id") or r["customer_id"] or "")
        return {**r, "customer": c.name if c else (r["sender"] or "mittente sconosciuto"), "known": c is not None, "matches": matches, "open": len(q.get("open", [])), "ready": len(q.get("lines", [])),
                "total": (q.get("totals") or {}).get("total"), "kind": (v.get("reading") or {}).get("kind", ""), "warnings": len((v.get("reading") or {}).get("warnings", []))}  # fmt: skip

    @app.get("/richieste/nuova", response_class=HTMLResponse)
    async def new_page(request: Request, esempio: str = "") -> Response:
        me = await need(request)
        sample = demo.BY_ID.get(esempio)
        return page(
            request,
            "nuova.html",
            me,
            samples=demo.SAMPLES,
            sample=sample,
            text=_body_of(sample.raw) if sample else "",
            customers=sorted(cat.customers.values(), key=lambda c: c.name),
        )

    @app.post("/richieste")
    async def receive(
        request: Request,
        testo: str = Form(""),
        mittente: str = Form(""),
        oggetto: str = Form(""),
        csrf: str = Form(""),
        file: UploadFile | None = None,
    ) -> Response:
        me = await need(request)
        check_csrf(request, csrf)
        async with d().pool.connection() as conn:
            cur = await conn.execute("SELECT count(*) AS n FROM run WHERE workspace = %s", (me.workspace,))
            n = await cur.fetchone()
        if me.demo and n and n["n"] >= max_runs:
            return page(
                request,
                "errore.html",
                me,
                429,
                code=429,
                message=f"La prova accetta al massimo {max_runs} messaggi. Se ne può iniziare una nuova.",
            )
        raw: str | bytes
        if file is not None and file.filename:
            if not file.filename.lower().endswith((".eml", ".txt")):
                return page(request, "errore.html", me, 415, code=415, message="Si accettano solo file .eml o .txt.")
            raw, source = await file.read(MAX_BODY), "file"
        else:
            if len(testo) > MAX_TEXT:
                return page(request, "errore.html", me, 413, code=413, message="Il testo supera i 40.000 caratteri.")
            c = cat.customers.get(mittente)
            head = f"Da: {c.contact} <{c.email}>\n" if c else ""
            subject = re.sub(r"[\r\n]+", " ", oggetto)[:200].strip()
            raw = (f"{head}Oggetto: {subject or 'Richiesta'}\n\n" if head or subject else "") + testo
            source = "incollata"
        try:
            run_id, new = await d().ingest(me.workspace, raw, source, actor=me.actor)
        except Refused as exc:
            return page(request, "errore.html", me, 422, code=422, message=str(exc))
        return back(f"/richieste/{run_id}") if new else back(f"/richieste/{run_id}", avviso="duplicato")

    async def run_or_404(me: Who, run_id: str) -> dict[str, Any]:
        async with d().pool.connection() as conn:
            row = await fetch_run(conn, me.workspace, run_id[:40])
        if row is None:
            raise HTTPException(404)
        return row

    @app.get("/richieste/{run_id}", response_class=HTMLResponse)
    async def run_page(request: Request, run_id: str, errore: str = "", avviso: str = "") -> Response:
        me = await need(request)
        r = await run_or_404(me, run_id)
        async with d().pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM run_event WHERE run_id = %s ORDER BY id", (run_id,))
            events = await cur.fetchall()
            cur = await conn.execute("SELECT * FROM approval WHERE run_id = %s ORDER BY id", (run_id,))
            approvals = await cur.fetchall()
            cur = await conn.execute(
                "SELECT id, kind, number, subject, at, recipient FROM outbox WHERE run_id = %s ORDER BY at", (run_id,)
            )
            sent = await cur.fetchall()
            cur = await conn.execute("SELECT * FROM memory_rule WHERE run_id = %s ORDER BY id", (run_id,))
            rules = await cur.fetchall()
        moving = r["status"] in MOVING
        if moving:
            request.state.nonce = secrets.token_urlsafe(18)
        v = r["view"] or {}
        rows = [_line(m, v) for m in (v.get("matches") or {}).values()]
        customer = cat.customers.get(v.get("customer_id") or r["mail_customer"] or "")
        last = events[-1]["id"] if events else 0
        tokens = sum(e["tokens_in"] + e["tokens_out"] for e in events)
        cost = sum((e["cost_usd"] for e in events), Decimal(0))
        preview = ""
        if r["status"] == "da_approvare" and v.get("quote", {}).get("questions"):
            preview = (
                v["quote"].get("question_mail")
                or drafting.question_mail({**v, "mail": r["parsed"], "today": d().today().isoformat()}, cat)
            )[1]
        late = await d().unread_replies(run_id)
        return page(
            request, "richiesta.html", me, r=r, v=v, rows=rows, lines=mail_view(r["parsed"], v), customer=customer, stages=stations(events, r["status"]), events=events, chart=waterfall(events),
            approvals=approvals, sent=sent, rules=rules, moving=moving, last_event=last, tokens=tokens, cost=cost, error=said(request), q=v.get("quote") or {}, preview=preview, late=[{"id": x["id"], "sender": x["sender"], "at": x["at"], "text": "\n".join(y["text"] for y in x["parsed"]["lines"])} for x in late], parts=_open_parts(v), only_context=bool(v.get("matches")) and any(m.get("held") for m in v["matches"].values()),
            customers=sorted(cat.customers.values(), key=lambda c: c.name), done=r["status"] in DONE, expired=bool((v.get("quote") or {}).get("totals")) and v["quote"]["totals"]["valid_until"] < d().today().isoformat(), notice="Questo messaggio era già stato ricevuto: è la stessa lavorazione." if avviso == "duplicato" else "",
        )  # fmt: skip

    def _open_parts(v: dict[str, Any]) -> list[dict[str, Any]]:
        """Each part nobody understood, whole, with what a person may do about it and the lines he would release."""
        reading = v.get("reading") or {}
        confirmed = v.get("confirmed") or []
        out = []
        for u in reading.get("unread", []):
            i = part_id(u)
            lines = [
                m["n"]
                for m in (v.get("matches") or {}).values()
                if m.get("held") and (not u.get("lines") or m["n"] in u["lines"])
            ]
            out.append({**u, "id": i, "confirmed": i in confirmed, "may": confirmable(u), "holds": lines})
        return out

    def _line(m: dict[str, Any], v: dict[str, Any]) -> dict[str, Any]:
        priced = next((x for x in (v.get("quote") or {}).get("lines", []) if x["n"] == m["n"]), None)
        item = cat.by_sku.get(m["sku"] or "")
        cands = []
        for c in m["candidates"]:
            i = cat.by_sku.get(c["sku"])
            if i is not None:
                cands.append({**c, "item": i, "diff": [A.ATTR_IT.get(k, k) for k in c["wrong"]]})
        return {**m, "priced": priced, "item": item, "cands": cands, "active": [c for c in cands if c["item"].active]}

    @app.get("/richieste/{run_id}/flusso")
    async def stream(request: Request, run_id: str, da: int = 0) -> Response:
        me = await need(request)
        await run_or_404(me, run_id)
        if streams.get(me.workspace, 0) >= 4 or sum(streams.values()) >= 150:
            raise HTTPException(429, "Troppi flussi aperti.")
        header = request.headers.get("last-event-id", "")
        start = int(header) if header.isdigit() and len(header) < 18 else max(0, da)

        async def events() -> AsyncIterator[str]:
            streams[me.workspace] = streams.get(me.workspace, 0) + 1
            last, end, beat = start, time.monotonic() + 300, time.monotonic()
            try:
                yield "retry: 1500\n\n"
                while time.monotonic() < end and not await request.is_disconnected():
                    async with d().pool.connection() as conn:
                        cur = await conn.execute(
                            "SELECT * FROM run_event WHERE run_id = %s AND id > %s ORDER BY id LIMIT 200", (run_id, last)
                        )
                        rows = await cur.fetchall()
                        cur = await conn.execute("SELECT status FROM run WHERE id = %s", (run_id,))
                        row = await cur.fetchone()
                    for e in rows:
                        last = e["id"]
                        data = {
                            "nodo": e["node"],
                            "nome": NODE_IT.get(e["node"], e["node"]),
                            "tipo": e["type"],
                            "ms": e["ms"],
                            "note": e["data"].get("note", []),
                            "stato": e["data"].get("stato"),
                        }
                        yield f"id: {last}\nevent: passo\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
                    if row is None or row["status"] not in MOVING:
                        yield f"event: fine\ndata: {json.dumps({'stato': row['status'] if row else 'chiuso'})}\n\n"
                        return
                    if time.monotonic() - beat > 10:
                        beat = time.monotonic()
                        yield ": attivo\n\n"
                    await asyncio.sleep(0.25)
            finally:
                streams[me.workspace] -= 1
                if streams[me.workspace] <= 0:
                    streams.pop(me.workspace, None)

        return StreamingResponse(events(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    @app.post("/richieste/{run_id}/decisione")
    async def decide(request: Request, run_id: str) -> Response:
        me = await need(request)
        form = await request.form()
        check_csrf(request, str(form.get("csrf", "")))
        r = await run_or_404(me, run_id)
        action = str(form.get("azione", ""))
        decision: dict[str, Any] = {
            "action": action,
            "actor": me.actor,
            "role": me.role,
            "quote_hash": str(form.get("bozza", "")),
            "page": str(form.get("pagina", "")),
        }
        if action == "correggi":
            decision["edits"], problem = edits_of(form, r["view"].get("matches") or {})
            if problem:
                return back(f"/richieste/{run_id}", errore=problem)
            if form.get("cliente"):
                decision["customer_id"] = str(form.get("cliente"))
            parts = [part_id(u) for u in (r["view"].get("reading") or {}).get("unread", [])]
            decision["confirm"] = [i for i in parts if form.get(f"parte_{i}") == "non_cambia"]
            decision["kind_ok"] = form.get("tipo") == "richiesta"
        if action == "approva":
            decision["ack_parts"] = [k.removeprefix("parte_") for k in form if k.startswith("parte_")]
            decision["ack_replies"] = [k.removeprefix("risposta_") for k in form if k.startswith("risposta_")]
        if action == "risposta":
            decision["text"] = str(form.get("testo", ""))[:20_000]
        try:
            await d().decide(me.workspace, run_id, decision)
        except Refused as exc:
            return back(f"/richieste/{run_id}", errore=str(exc))
        return back(f"/richieste/{run_id}")

    @app.post("/richieste/{run_id}/avvia")
    async def start_run(request: Request, run_id: str, csrf: str = Form("")) -> Response:
        me = await need(request)
        check_csrf(request, csrf)
        await run_or_404(me, run_id)
        try:
            await d().process(me.workspace, run_id, me.actor)
        except Refused as exc:
            return back(f"/richieste/{run_id}", errore=str(exc))
        return back(f"/richieste/{run_id}")

    @app.post("/richieste/{run_id}/riapri")
    async def reopen(request: Request, run_id: str, csrf: str = Form("")) -> Response:
        me = await need(request)
        check_csrf(request, csrf)
        await run_or_404(me, run_id)
        try:
            await d().reopen(me.workspace, run_id, me.actor)
        except Refused as exc:
            return back(f"/richieste/{run_id}", errore=str(exc))
        return back(f"/richieste/{run_id}")

    def edits_of(form: Any, matches: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
        """Only real changes of lines that exist become edits."""
        out: list[dict[str, Any]] = []
        for key, m in matches.items():
            e: dict[str, Any] = {"n": m["n"]}
            choice = str(form.get(f"articolo_{key}", "")).strip()
            other = str(form.get(f"altro_{key}", "")).strip().upper()
            if choice == "altro":
                if not other:
                    return [], f"Riga {key}: scrivere il codice dell'articolo."
                choice = other
            if choice in ("escludi", "ignora"):
                e["exclude"], e["declare"] = True, choice == "escludi"
            elif choice:
                if m["excluded"]:
                    e["exclude"] = False
                if choice != (m["sku"] or ""):
                    e["sku"] = choice
            qty = str(form.get(f"quantita_{key}", "")).strip()
            if qty:
                value = _number(qty)
                if value is None:
                    return [], f"Riga {key}: la quantità non è un numero."
                # a doubtful quantity counts as confirmed only if somebody changed it or ticked it: the field is pre-filled
                if f"{value.normalize():f}" != (m["qty"] or "") or (m["qty_why"] and form.get(f"conferma_{key}")):
                    e["qty"] = f"{value.normalize():f}"
            if m.get("held") and form.get(f"tieni_{key}"):
                e["keep"] = True  # decided as it is, with the open parts in front of the person
            if len(e) > 1:
                out.append(e)
        return out, ""

    def _number(text: str) -> Decimal | None:
        from quotedesk.textnorm import parse_number

        try:
            return parse_number(text)
        except InvalidOperation:  # pragma: no cover - parse_number admits only digits
            return None

    @app.get("/richieste/{run_id}/bozza.pdf")
    async def draft_pdf(request: Request, run_id: str) -> Response:
        me = await need(request)
        r = await run_or_404(me, run_id)
        q = (r["view"] or {}).get("quote") or {}
        if not q.get("lines"):
            raise HTTPException(404, "Non c'è ancora una bozza.")
        body = await asyncio.to_thread(
            quote_pdf.build,
            {**q, "customer_id": r["view"].get("customer_id")},
            cat,
            recipient=r["sender"],
            subject=r["subject"],
            today=r["created_at"].date().isoformat(),
        )
        return Response(
            body, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="bozza-{run_id[-6:]}.pdf"'}
        )

    # --- outbox -------------------------------------------------------------------------------------------------------
    @app.get("/posta", response_class=HTMLResponse)
    async def outbox(request: Request) -> Response:
        me = await need(request)
        async with d().pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM outbox WHERE workspace = %s ORDER BY at DESC LIMIT 200", (me.workspace,))
            rows = await cur.fetchall()
        for r in rows:
            c = cat.customers.get((r["quote"] or {}).get("customer_id") or "")
            r["customer"] = c.name if c else r["recipient"]
        return page(request, "posta.html", me, rows=rows)

    async def message_or_404(me: Who, out_id: str) -> dict[str, Any]:
        async with d().pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM outbox WHERE id = %s AND workspace = %s", (out_id[:40], me.workspace))
            row = await cur.fetchone()
        if row is None:
            raise HTTPException(404)
        return row

    @app.get("/posta/{out_id}", response_class=HTMLResponse)
    async def message(request: Request, out_id: str) -> Response:
        me = await need(request)
        return page(request, "messaggio.html", me, r=await message_or_404(me, out_id))

    @app.get("/posta/{out_id}/offerta.pdf")
    async def sent_pdf(request: Request, out_id: str) -> Response:
        me = await need(request)
        r = await message_or_404(me, out_id)
        if not r["quote"]:
            raise HTTPException(404, "Questo messaggio non ha un'offerta allegata.")
        q = r["quote"]
        body = await asyncio.to_thread(
            quote_pdf.build,
            q,
            cat,
            recipient=r["recipient"],
            subject=r["subject"].removeprefix("Offerta: "),
            number=r["number"],
            today=q["date"],
        )
        return Response(
            body, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{r["number"]}.pdf"'}
        )

    # --- memory -------------------------------------------------------------------------------------------------------
    @app.get("/memoria", response_class=HTMLResponse)
    async def memory_page(request: Request, errore: str = "") -> Response:
        me = await need(request)
        async with d().pool.connection() as conn:
            cur = await conn.execute(
                "SELECT * FROM memory_rule WHERE workspace = %s ORDER BY (status = 'proposta') DESC, id DESC", (me.workspace,)
            )
            rows = await cur.fetchall()
        from quotedesk.desk import _rule

        for r in rows:
            c = cat.customers.get(r["customer_id"])
            r["customer"], r["says"] = c.name if c else r["customer_id"], _rule(r).says()
            item = cat.by_sku.get(r["value"])
            r["item_desc"] = item.desc if item else ""
        return page(request, "memoria.html", me, rows=rows, error=said(request))

    @app.post("/memoria/{rule_id}")
    async def memory_decide(request: Request, rule_id: int, azione: str = Form(""), csrf: str = Form("")) -> Response:
        me = await need(request)
        check_csrf(request, csrf)
        try:
            await d().decide_rule(me.workspace, rule_id, azione, me.actor, me.role)
        except Refused as exc:
            return back("/memoria", errore=str(exc))
        return back("/memoria")

    # --- catalogue ----------------------------------------------------------------------------------------------------
    @app.get("/catalogo", response_class=HTMLResponse)
    async def search_page(request: Request, q: str = "", cliente: str = "") -> Response:
        me = await need(request)
        q = q[:160].strip()
        found: dict[str, Any] = {}
        if q:
            if not search_limit.allow(ip(request)):
                raise HTTPException(429, "Troppe ricerche in poco tempo.")
            desk_ = d()
            vec, words, both = (
                await desk_.hybrid.vectors.search(q, 5),
                await desk_.hybrid.bm25.search(q, 5),
                await desk_.hybrid.search(q, 5),
            )
            customer = cat.customers.get(cliente)
            rules = await desk_.approved_rules(me.workspace, customer.id) if customer else []
            match = await desk_.matcher.match(q, rules=rules)

            def listing(hits: list[Any]) -> list[dict[str, Any]]:
                return [{"item": cat.by_sku[h.sku], "score": h.score} for h in hits]

            wanted = [
                (A.ATTR_IT.get(k, k), ", ".join(sorted(A.FAMILY_IT.get(x, x) if k == "family" else x for x in vals)))
                for k, vals in A.parse(fix_typos(q, desk_.matcher.vocabulary)).items()
            ]
            found = {
                "columns": [("Vettori", listing(vec)), ("BM25", listing(words)), ("Fusione", listing(both))],
                "match": match,
                "wanted": wanted,
                "item": cat.by_sku.get(match.sku or ""),
            }
        groups: dict[str, int] = {}
        for i in cat.items:
            groups[i.group] = groups.get(i.group, 0) + 1
        return page(
            request,
            "catalogo.html",
            me,
            query=q,
            found=found,
            groups=groups,
            total=len(cat.items),
            by_sku=cat.by_sku,
            customers=sorted(cat.customers.values(), key=lambda c: c.name),
            cliente=cliente,
        )

    @app.get("/catalogo/{sku}", response_class=HTMLResponse)
    async def item_page(request: Request, sku: str) -> Response:
        me = await need(request)
        item = cat.by_sku.get(sku)
        if item is None:
            raise HTTPException(404)
        return page(request, "articolo.html", me, i=item, tiers=_price_table(item), new=cat.by_sku.get(item.replaced_by or ""))

    def _price_table(item: Item) -> list[dict[str, Any]]:
        steps = [Decimal(item.min_qty)] + [Decimal(q) for q, _ in item.tiers]
        out = []
        for cls in ("A", "B", "C"):
            c = next(x for x in cat.customers.values() if x.cls == cls)
            out.append(
                {
                    "cls": cls,
                    "discount": c.discounts.get(item.group, "0"),
                    "prices": [(q, pricing.net_price(item, c, q)[0]) for q in steps],
                }
            )
        return out

    # --- quality, traces, log, status ---------------------------------------------------------------------------------
    @app.get("/qualita", response_class=HTMLResponse)
    async def quality(request: Request) -> Response:
        me = await need(request)
        return page(request, "qualita.html", me, dev=load_json("evals", "results", "dev.json"), ret=load_json("evals", "results", "retrieval.json"), sim=load_json("docs", "simulation.json"),
                    fresh=load_json("evals", "results", "fresh.json"), review=load_json("evals", "results", "review-1.json"), f1=load_json("evals", "blind-1", "first_run", "holdout.json"), a1=load_json("evals", "results", "blind-1-after.json"),
                    f2=load_json("evals", "blind-2", "first_run", "holdout.json"), f2p=load_json("evals", "blind-2", "first_run", "plain.json"), f2m=load_json("evals", "blind-2", "first_run", "messy.json"), a2=load_json("evals", "results", "blind-2-after.json"), abl=load_json("evals", "results", "ablation.json"))  # fmt: skip

    @app.get("/registro", response_class=HTMLResponse)
    async def log_page(request: Request) -> Response:
        me = await need(request)
        async with d().pool.connection() as conn:
            ok, n, why = await verify_audit(conn, me.workspace)
            cur = await conn.execute("SELECT * FROM audit WHERE workspace = %s ORDER BY seq DESC LIMIT 200", (me.workspace,))
            rows = await cur.fetchall()
        return page(request, "registro.html", me, rows=rows, intact=ok, n=n, why=why)

    @app.get("/stato", response_class=HTMLResponse)
    async def status_page(request: Request) -> Response:
        me = await need(request)
        async with d().pool.connection() as conn:
            cur = await conn.execute(
                """SELECT e.node, count(*) AS n, percentile_cont(0.5) WITHIN GROUP (ORDER BY e.ms) AS p50, percentile_cont(0.95) WITHIN GROUP (ORDER BY e.ms) AS p95,
                          sum(e.tokens_in + e.tokens_out) AS tokens, sum(e.cost_usd) AS cost, count(*) FILTER (WHERE e.type = 'errore') AS errors
                   FROM run_event e JOIN run r ON r.id = e.run_id WHERE r.workspace = %s AND e.type IN ('fine', 'errore') AND e.ms IS NOT NULL GROUP BY e.node""",
                (me.workspace,),
            )
            nodes = {r["node"]: r for r in await cur.fetchall()}
            cur = await conn.execute(
                "SELECT count(*) AS n, coalesce(sum(recovered), 0) AS recovered, count(*) FILTER (WHERE status = 'errore') AS errors FROM run WHERE workspace = %s",
                (me.workspace,),
            )
            runs = await cur.fetchone()
            cur = await conn.execute("SELECT count(*) AS n FROM catalogue_vector")
            vec = await cur.fetchone()
            cur = await conn.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            ext = await cur.fetchone()
        rows = [
            {**nodes[n], "name": NODE_IT[n], "graph": GRAPH_OF.get(n, "preventivo"), "tools": sorted(PERMISSIONS[n])}
            for n in PERMISSIONS
            if n in nodes
        ]
        tools = [{"name": NODE_IT[n], "tools": sorted(t)} for n, t in PERMISSIONS.items()]
        return page(
            request,
            "stato.html",
            me,
            nodes=rows,
            runs=runs,
            vectors=vec,
            ext=ext,
            limits=d().settings.limits,
            max_lines=MAX_REQUESTS,
            settings=d().settings,
            model=d().deps.model is not None,
            tools=tools,
            degraded=d().hybrid.degraded,
        )

    @app.get("/health")
    async def health() -> Response:
        async with d().pool.connection() as conn:
            await conn.execute("SELECT 1")
        return JSONResponse({"stato": "ok", "versione": __version__, "articoli": len(cat.items)})

    # --- JSON ---------------------------------------------------------------------------------------------------------
    @app.get("/api/richieste")
    async def api_runs(request: Request) -> Response:
        me = await need(request)
        async with d().pool.connection() as conn:
            cur = await conn.execute(
                "SELECT r.id, r.status, r.view, r.created_at, r.updated_at, r.error, e.sender, e.subject, e.sent_on, e.customer_id FROM run r JOIN email e ON e.id = r.email_id "
                "WHERE r.workspace = %s ORDER BY r.created_at DESC LIMIT 200",
                (me.workspace,),
            )
            rows = [_row(r) for r in await cur.fetchall()]
        return JSONResponse(
            [
                {
                    "id": r["id"],
                    "stato": r["status"],
                    "cliente": r["customer"],
                    "oggetto": r["subject"],
                    "righe_pronte": r["ready"],
                    "righe_aperte": r["open"],
                    "totale": r["total"],
                }
                for r in rows
            ]
        )

    @app.get("/api/richieste/{run_id}")
    async def api_run(request: Request, run_id: str) -> Response:
        me = await need(request)
        r = await run_or_404(me, run_id)
        v = r["view"] or {}
        return JSONResponse({"id": r["id"], "stato": r["status"], "oggetto": r["subject"], "mittente": r["sender"], "errore": r["error"], "riprese": r["recovered"], "lettura": v.get("reading"),
                             "righe": list((v.get("matches") or {}).values()), "pagina": r["page"], "parti": [{"id": u["id"], "testo": u["text"], "confermabile": u["may"]} for u in _open_parts(v)], "offerta": v.get("quote"), "esito": v.get("result")})  # fmt: skip

    app.state.box = state
    return app


def _body_of(raw: str) -> str:
    """What a person would paste: the message without its technical headers."""
    from quotedesk.mailparse import parse

    mail = parse(raw)
    return "\n".join(x.text for x in mail.lines).strip()


async def serve(host: str, port: int) -> None:
    config = uvicorn.Config(
        create_app(),
        host=host,
        port=port,
        proxy_headers=True,
        forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"),
        log_level="warning",
        timeout_graceful_shutdown=5,
    )
    server = uvicorn.Server(config)
    print(f"quote-desk {__version__} on http://{host}:{port} ({re.sub(r':[^:@/]+@', ':***@', dsn())})", flush=True)
    await server.serve()


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8162")))
    args = ap.parse_args()
    with asyncio.Runner(loop_factory=loop_factory) as runner:
        runner.run(serve(args.host, args.port))


if __name__ == "__main__":
    main()
