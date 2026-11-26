# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""The quote as a PDF: A4, embedded fonts, no network, the same bytes for the same quote."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from fpdf import FPDF
from fpdf.enums import XPos, YPos

from quotedesk.catalogue import Catalogue
from quotedesk.drafting import COMPANY, UNIT_IT, it_date, short_date
from quotedesk.pricing import fmt_eur, fmt_num, fmt_qty, fmt_unit_price

FONTS = Path(__file__).resolve().parent / "static" / "fonts"
INK, MUTED, LINE, ACCENT = (31, 37, 43), (96, 104, 112), (214, 219, 224), (14, 94, 122)
COLS = [(9, "n."), (32, "Codice"), (66, "Descrizione"), (20, "Q.tà"), (25, "Prezzo netto"), (28, "Importo")]


class _Doc(FPDF):
    draft = False
    number = ""

    def header(self) -> None:
        self.set_fill_color(*ACCENT)
        self.rect(0, 0, 210, 3, style="F")
        self.set_xy(15, 14)
        self.set_text_color(*INK)
        self.set_font("QD", "B", 12)
        self.cell(0, 6, COMPANY["name"], new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.set_font("QD", "", 8)
        self.set_text_color(*MUTED)
        self.cell(0, 4, f"{COMPANY['address']}  ·  {COMPANY['vat']}  ·  {COMPANY['email']}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.ln(6)

    def footer(self) -> None:
        self.set_y(-14)
        self.set_font("QD", "", 7.5)
        self.set_text_color(*MUTED)
        self.cell(110, 4, f"{COMPANY['note']}{'  BOZZA non approvata.' if self.draft else ''}")
        self.cell(70, 4, f"{self.number}  ·  pagina {self.page_no()}", align="R")


def build(
    quote: dict[str, Any], catalogue: Catalogue, *, recipient: str, subject: str, number: str = "", today: str = ""
) -> bytes:
    """``number`` empty: a draft, and the page says so."""
    t = quote["totals"]
    doc = _Doc(format="A4", unit="mm")
    doc.draft, doc.number = not number, number or "Bozza"
    stamp = date.fromisoformat(today) if today else date(2026, 1, 1)
    doc.set_creation_date(datetime(stamp.year, stamp.month, stamp.day, 9, tzinfo=UTC))
    doc.set_title(f"Offerta {number or 'bozza'}")
    doc.set_lang("it")
    doc.set_margins(15, 14, 15)
    doc.set_auto_page_break(True, margin=20)
    doc.add_font("QD", "", str(FONTS / "qd-sans-400.ttf"))
    doc.add_font("QD", "B", str(FONTS / "qd-sans-600.ttf"))
    doc.add_page()
    customer = catalogue.customers.get(quote.get("customer_id") or "")

    doc.set_text_color(*INK)
    doc.set_font("QD", "B", 19)
    doc.cell(0, 9, f"Offerta {number}" if number else "Offerta (bozza)", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    doc.set_font("QD", "", 9.5)
    doc.set_text_color(*MUTED)
    when = f"{it_date(today)}  ·  " if today else ""
    doc.cell(0, 5.5, f"{when}valida fino al {it_date(t['valid_until'])}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    doc.ln(4)
    doc.set_text_color(*INK)
    doc.set_font("QD", "B", 10)
    doc.cell(0, 5, customer.name if customer else recipient or "Cliente da confermare", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    doc.set_font("QD", "", 9)
    doc.set_text_color(*MUTED)
    if customer:
        doc.cell(0, 4.6, f"{customer.contact}  ·  {recipient}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    if subject:
        doc.cell(0, 4.6, f"Rif. vostra richiesta: {subject[:90]}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    doc.ln(5)

    _table_head(doc)
    for i, x in enumerate(quote["lines"], 1):
        _row(doc, i, x)
    doc.ln(3)
    _totals(doc, t)
    doc.ln(4)
    doc.set_font("QD", "", 8.5)
    doc.set_text_color(*MUTED)
    notes = [f"Pagamento: {customer.payment.rstrip('.')}." if customer else "Pagamento: da concordare."]
    late = max((x["ships"] for x in quote["lines"]), default="")
    if late:
        notes.append(f"Spedizione prevista entro il {it_date(late)}, salvo il venduto.")
    notes += [n[0].upper() + n[1:] + "." for n in t["notes"]]
    if t["vat_rate"] == "0":
        notes.append(t["vat_text"] + ".")
    for n in notes:
        doc.multi_cell(0, 4.4, n, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    return bytes(doc.output())


def _table_head(doc: _Doc) -> None:
    doc.set_font("QD", "B", 8)
    doc.set_text_color(*MUTED)
    doc.set_draw_color(*LINE)
    for w, label in COLS:
        doc.cell(w, 6, label, border="B", align="R" if label in ("Q.tà", "Prezzo netto", "Importo") else "L")
    doc.ln(6.5)


def _row(doc: _Doc, i: int, x: dict[str, Any]) -> None:
    per = f"/{x['price_per']}" if x["price_per"] != 1 else ""
    detail = []
    if x["discount"] not in ("0", ""):
        detail.append(
            f"listino {fmt_unit_price(x['list_price'])} €{per}, sconto {x['discount']}%"
            + (f" + {x['tier']}%" if x["tier"] != "0" else "")
        )
    elif x["tier"] != "0":
        detail.append(f"listino {fmt_unit_price(x['list_price'])} €{per}, sconto quantità {x['tier']}%")
    detail += x["notes"]
    detail.append(f"spedizione {short_date(x['ships'])}")
    detail_text = "; ".join(detail)
    doc.set_font("QD", "", 9)
    lines: Any = doc.multi_cell(COLS[2][0] - 2, 4.4, x["desc"], dry_run=True, output="LINES")
    doc.set_font("QD", "", 7.5)
    small: Any = doc.multi_cell(COLS[2][0] - 2, 3.6, detail_text, dry_run=True, output="LINES")
    height = 4.4 * len(lines) + 3.6 * len(small) + 2.5
    if doc.get_y() + height > doc.h - 24:
        doc.add_page()
        _table_head(doc)
    y = doc.get_y()
    doc.set_text_color(*INK)
    doc.set_font("QD", "", 9)
    doc.set_xy(15, y)
    doc.cell(COLS[0][0], 4.4, str(i))
    doc.cell(COLS[1][0], 4.4, x["sku"])
    x0 = doc.get_x()
    doc.set_xy(x0 + COLS[2][0], y)
    doc.cell(COLS[3][0], 4.4, f"{fmt_qty(x['qty'])} {UNIT_IT[x['unit']]}", align="R")
    doc.cell(COLS[4][0], 4.4, f"{fmt_unit_price(x['net'])} €{per}", align="R")
    doc.set_font("QD", "B", 9)
    doc.cell(COLS[5][0], 4.4, fmt_eur(x["total"]), align="R")
    doc.set_font("QD", "", 9)
    doc.set_xy(x0, y)
    doc.multi_cell(COLS[2][0] - 2, 4.4, x["desc"], new_x=XPos.LEFT, new_y=YPos.NEXT, align="L")
    doc.set_font("QD", "", 7.5)
    doc.set_text_color(*MUTED)
    doc.set_x(x0)
    doc.multi_cell(COLS[2][0] - 2, 3.6, detail_text, align="L", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    doc.set_draw_color(*LINE)
    doc.line(15, y + height - 0.6, 195, y + height - 0.6)
    doc.set_y(y + height + 0.6)


def _totals(doc: _Doc, t: dict[str, Any]) -> None:
    if doc.get_y() > doc.h - 62:
        doc.add_page()
    rows = [("Merce", fmt_eur(t["goods"]))]
    if t["handling"] != "0.00":
        rows.append(("Contributo di gestione", fmt_eur(t["handling"])))
    rows.append(("Trasporto", "porto franco" if t["transport"] == "0.00" else fmt_eur(t["transport"])))
    rows.append(("Imponibile", fmt_eur(t["taxable"])))
    rows.append((f"IVA {t['vat_rate']}%" if t["vat_rate"] != "0" else "IVA (non imponibile)", fmt_eur(t["vat"])))
    for label, value in rows:
        doc.set_x(115)
        doc.set_font("QD", "", 9.5)
        doc.set_text_color(*MUTED)
        doc.cell(45, 5.4, label)
        doc.set_text_color(*INK)
        doc.cell(35, 5.4, value, align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    y = doc.get_y() + 1
    doc.set_draw_color(*ACCENT)
    doc.set_line_width(0.5)
    doc.line(115, y, 195, y)
    doc.set_line_width(0.2)
    doc.set_xy(115, y + 1.5)
    doc.set_font("QD", "B", 12)
    doc.cell(40, 7, "Totale")
    doc.cell(40, 7, fmt_eur(t["total"]), align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    doc.set_font("QD", "", 8)
    doc.set_text_color(*MUTED)
    doc.set_x(115)
    doc.cell(80, 4.4, f"peso indicativo {fmt_num(t['weight'])} kg", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
