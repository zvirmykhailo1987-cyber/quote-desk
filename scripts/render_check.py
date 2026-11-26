# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Walk the console in a real browser and check what is rendered, not what the HTML says.

Every screen at 1280 and 375 px, light and dark: page overflow, text cut by its box, text contrast (WCAG AA), console
errors, and that no script runs outside the page of a run in progress. Screenshots go to ``out/shots``.

    python scripts/render_check.py --url http://127.0.0.1:8162 [--docs]     # needs playwright with Chromium

``--docs`` also refreshes the pictures in docs/. Writes evals/results/render.json.
"""

from __future__ import annotations

import argparse
import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from playwright.sync_api import Browser, Page, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SHOTS = ROOT / "out" / "shots"
CORRECTED = """Buongiorno, preventivo per:
200 viti TE M8x20 inox A2
100 dadi M8 inox A2
una cassetta attrezzi completa
Correggo: le viti sono 300, non 200.
"""
WIDTHS = {1280: 900, 375: 812}

PROBE = r"""
() => {
  const out = {overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth, clipped: [], contrast: []};
  const cv = document.createElement('canvas'); cv.width = cv.height = 1;
  const cx = cv.getContext('2d', {willReadFrequently: true});
  const rgba = c => { cx.clearRect(0,0,1,1); cx.fillStyle = '#000'; cx.fillStyle = c; cx.fillRect(0,0,1,1); const d = cx.getImageData(0,0,1,1).data; return [d[0], d[1], d[2], d[3] / 255]; };
  const lum = c => { const f = v => { v /= 255; return v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; }; return .2126 * f(c[0]) + .7152 * f(c[1]) + .0722 * f(c[2]); };
  const over = (a, b) => { const k = a[3]; return [0,1,2].map(i => a[i] * k + b[i] * (1 - k)).concat(1); };
  const bgOf = el => { const stack = []; for (let e = el; e; e = e.parentElement) { const c = rgba(getComputedStyle(e).backgroundColor); if (c[3] > 0) stack.push(c); if (c[3] === 1) break; } let base = [255,255,255,1]; for (const c of stack.reverse()) base = over(c, base); return base; };
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const seen = new Set();
  while (walk.nextNode()) {
    const t = walk.currentNode.textContent.trim(); if (!t) continue;
    const el = walk.currentNode.parentElement; if (!el || seen.has(el)) continue; seen.add(el);
    const st = getComputedStyle(el); const r = el.getBoundingClientRect();
    if (st.visibility === 'hidden' || !r.width || !r.height || el.closest('.sr, noscript, script, style, option')) continue;
    const svg = el.closest('svg'); const fg = rgba(svg ? st.fill : st.color);
    const bg = bgOf(svg ? svg.parentElement : el); const c = over(fg, bg);
    const l1 = lum(c), l2 = lum(bg); const ratio = (Math.max(l1, l2) + .05) / (Math.min(l1, l2) + .05);
    const size = parseFloat(st.fontSize), bold = parseInt(st.fontWeight) >= 600; const need = size >= 24 || (bold && size >= 18.7) ? 3 : 4.5;
    if (ratio < need - .02) out.contrast.push(t.slice(0, 40) + ' ' + ratio.toFixed(2));
    if (!svg && el.scrollWidth > el.clientWidth + 2 && st.overflowX !== 'visible' && !['auto', 'scroll'].includes(st.overflowX) && st.display !== 'inline') out.clipped.push(t.slice(0, 40));
    if (!svg && r.right > innerWidth + 2 && !el.closest('.table-wrap, .chart-wrap, nav.main, .mail-body')) out.clipped.push('>' + t.slice(0, 40));
  }
  return out;
}
"""


def visit(page: Page, url: str, name: str, results: list[dict[str, Any]], width: int, scheme: str, full: bool = True) -> None:
    page.goto(url, wait_until="load")
    page.evaluate("document.fonts.ready")
    p = page.evaluate(PROBE)
    path = SHOTS / f"{name}-{width}-{scheme}.png"
    page.screenshot(path=str(path), full_page=full)
    results.append(
        {
            "screen": name,
            "width": width,
            "scheme": scheme,
            "overflow_px": p["overflow"],
            "clipped": p["clipped"][:6],
            "contrast": p["contrast"][:6],
        }
    )


def post(page: Page, selector: str) -> None:
    page.locator(selector).first.click()
    page.wait_load_state("load") if hasattr(page, "wait_load_state") else page.wait_for_load_state("load")


def settle(page: Page, base: str, seconds: float = 40) -> None:
    """Until the seeded workspace stops moving."""
    end = time.time() + seconds
    while time.time() < end:
        data = page.request.get(f"{base}/api/richieste").json()
        if len(data) >= 10 and not any(r["stato"] in ("in_coda", "in_corso") for r in data):
            return
        time.sleep(0.5)


def finish(page: Page, run_url: str, seconds: float = 40) -> None:
    end = time.time() + seconds
    while time.time() < end:
        if page.request.get(run_url.replace("/richieste/", "/api/richieste/")).json()["stato"] not in ("in_coda", "in_corso"):
            return
        time.sleep(0.3)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8162")
    ap.add_argument("--docs", action="store_true")
    args = ap.parse_args()
    base = args.url.rstrip("/")
    SHOTS.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    errors: list[str] = []
    with sync_playwright() as pw:
        browser: Browser = pw.chromium.launch()
        for scheme in ("light", "dark"):
            ctx = browser.new_context(viewport={"width": 1280, "height": 900}, color_scheme=scheme, locale="it-IT")
            page = ctx.new_page()
            page.on("console", lambda m: errors.append(m.text) if m.type in ("error", "warning") else None)
            page.on("pageerror", lambda e: errors.append(str(e)))
            visit(page, f"{base}/", "inizio", results, 1280, scheme)
            page.set_viewport_size({"width": 375, "height": 812})
            visit(page, f"{base}/", "inizio", results, 375, scheme)
            page.set_viewport_size({"width": 1280, "height": 900})
            post(page, "text=Inizia la prova")
            settle(page, base)
            runs = {r["oggetto"]: r["id"] for r in page.request.get(f"{base}/api/richieste").json()}
            live = f"{base}/richieste/{runs['preventivo bulloneria']}"
            visit(page, live, "richiesta-nuova", results, 1280, scheme)
            page.set_viewport_size({"width": 375, "height": 812})
            visit(page, live, "richiesta-nuova", results, 375, scheme)
            page.set_viewport_size({"width": 1280, "height": 900})
            page.locator("text=Elabora la richiesta").first.click()
            page.wait_for_selector("#diretta", timeout=5000)
            page.wait_for_timeout(1200)
            page.screenshot(path=str(SHOTS / f"richiesta-diretta-1280-{scheme}.png"))
            results.append(
                {
                    "screen": "richiesta-diretta",
                    "width": 1280,
                    "scheme": scheme,
                    "stations_lit": page.locator(".st[data-stato]").count(),
                    **_probe(page),
                }
            )
            finish(page, live)
            page.wait_for_selector("#diretta", state="detached", timeout=20000)
            results.append({"screen": "live page reloads by itself", "ok": page.locator("text=Decisione").count() > 0})
            screens = {
                "richieste": "/richieste", "nuova": "/richieste/nuova?esempio=inoltrata", "richiesta-ambigua": live.removeprefix(base),
                "richiesta-chiara": f"/richieste/{runs['Richiesta offerta viteria e varie']}", "richiesta-ostile": f"/richieste/{runs['Richiesta preventivo urgente']}",
                "richiesta-sconosciuto": f"/richieste/{runs['Info prezzi']}", "richiesta-conflitto": f"/richieste/{runs['ricambi nastro trasportatore']}", "richiesta-ordine": f"/richieste/{runs['Conferma ordine 4471']}",
                "posta": "/posta", "memoria": "/memoria", "catalogo": "/catalogo", "catalogo-cerca": "/catalogo?q=viti+TE+M8x40+zincate", "articolo": "/catalogo/VTE-08035-8Z", "qualita": "/qualita",
                "registro": "/registro", "stato": "/stato", "errore": "/nessuna-pagina",
            }  # fmt: skip
            page.goto(f"{base}/posta")
            m = re.search(r'href="(/posta/o-[0-9a-f]+)"', page.content())
            if m:
                screens["messaggio"] = m[1]
            for width, height in WIDTHS.items():
                page.set_viewport_size({"width": width, "height": height})
                if width == 375:
                    visit(page, live, "richiesta-ambigua", results, width, scheme)
                for name, path in screens.items():
                    visit(page, base + path, name, results, width, scheme)
            page.set_viewport_size({"width": 1280, "height": 900})
            # a message that corrects itself and has a part nobody read: the confirmations
            page.goto(f"{base}/richieste/nuova")
            page.fill("textarea[name=testo]", CORRECTED)
            page.fill("input[name=oggetto]", "Preventivo con correzione")
            page.select_option("select[name=mittente]", "C001")
            page.locator("text=Elabora la richiesta").first.click()
            page.wait_for_load_state("load")
            odd = page.url.partition("?")[0]
            finish(page, odd)
            for width, height in WIDTHS.items():
                page.set_viewport_size({"width": width, "height": height})
                visit(page, odd, "richiesta-correzione", results, width, scheme)
            page.set_viewport_size({"width": 1280, "height": 900})
            # the customer's question, the waiting state, the answer, the approval
            page.goto(live)
            page.locator("text=Approva la domanda").first.click()
            finish(page, live)
            visit(page, live, "richiesta-attesa", results, 1280, scheme)
            page.set_viewport_size({"width": 375, "height": 812})
            visit(page, live, "richiesta-attesa", results, 375, scheme)
            page.set_viewport_size({"width": 1280, "height": 900})
            page.goto(live)
            page.fill("textarea[name=testo]", "1) DIN 933\n2) zincati\n3) zincate\n4) inox\n5) NBR")
            page.locator("text=Riprendi con questa risposta").click()
            finish(page, live)
            visit(page, live, "richiesta-risposta", results, 1280, scheme)
            page.set_viewport_size({"width": 375, "height": 812})
            visit(page, live, "richiesta-risposta", results, 375, scheme)
            page.set_viewport_size({"width": 1280, "height": 900})
            data = page.request.get(live.replace("/richieste/", "/api/richieste/")).json()
            results.append(
                {
                    "screen": "answer of the customer settles the open lines",
                    "ok": sum(1 for x in data["righe"] if x["ready"]) >= 4,
                    "ready": sum(1 for x in data["righe"] if x["ready"]),
                }
            )
            ctx.close()
        # a browser without JavaScript still works
        ctx = browser.new_context(java_script_enabled=False, locale="it-IT")
        page = ctx.new_page()
        page.goto(base)
        page.locator("text=Inizia la prova").first.click()
        page.wait_for_timeout(4000)
        page.goto(f"{base}/richieste")
        results.append({"screen": "works without JavaScript", "ok": "Da approvare" in page.content()})
        ctx.close()
        browser.close()
    bad = [r for r in results if r.get("overflow_px", 0) > 0 or r.get("clipped") or r.get("contrast") or r.get("ok") is False]
    expected = [e for e in errors if "404" in e]  # the error page is visited on purpose
    other = [e for e in errors if e not in expected]
    out = {
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "checked": len(results),
        "problems": bad,
        "console_errors": other[:20],
    }
    (ROOT / "evals" / "results" / "render.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n"
    )
    print(json.dumps(out, ensure_ascii=False, indent=1))
    if args.docs:
        for src, dst in (("inizio-1280-light", "screenshot-home"), ("richiesta-ambigua-1280-light", "screenshot-request"), ("richiesta-diretta-1280-dark", "screenshot-live-dark"),
                         ("qualita-1280-light", "screenshot-quality"), ("richiesta-ambigua-375-light", "screenshot-phone"), ("richieste-1280-light", "screenshot-inbox")):  # fmt: skip
            (ROOT / "docs" / f"{dst}.png").write_bytes((SHOTS / f"{src}.png").read_bytes())
    raise SystemExit(1 if bad or other else 0)


def _probe(page: Page) -> dict[str, Any]:
    p = page.evaluate(PROBE)
    return {"overflow_px": p["overflow"], "clipped": p["clipped"][:6], "contrast": p["contrast"][:6]}


if __name__ == "__main__":
    main()
