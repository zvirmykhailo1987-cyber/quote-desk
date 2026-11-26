# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Prices, by code only. No model, no float, no number taken from the e-mail.

Order of the calculation, each step rounded half up and visible on the quote:

1. quantity brought to the pack (always up, never down) and to the line minimum;
2. net unit price = list price, less the customer's cascade discount ("40+10"), less the quantity tier; 4 decimals;
3. line total = net unit price x quantity / price unit; 2 decimals;
4. handling fee below the minimum order, transport by weight and zone, free above a threshold;
5. VAT once per rate on the taxable total.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from typing import Any

from quotedesk.catalogue import Customer, Item
from quotedesk.reader import add_workdays

CENT = Decimal("0.01")
UNIT = Decimal("0.0001")
VAT_RATE = Decimal("22")
MIN_ORDER = Decimal("150.00")  # below this taxable value of goods a handling fee is added
HANDLING_FEE = Decimal("12.00")
FREE_TRANSPORT = Decimal("500.00")
MIN_MARGIN = Decimal("1.08")  # below cost x this, only a manager may approve
VALID_DAYS, VALID_DAYS_VOLATILE = 15, 7
MAX_QTY = Decimal("1000000")

ZONES = {
    1: {"PD", "VI", "VR", "VE", "TV", "RO", "BL"},
    2: {"TN", "BZ", "UD", "GO", "PN", "TS", "BG", "BS", "CR", "MN", "MI", "MB", "LO", "LC", "CO", "VA", "SO", "PV", "TO", "CN", "AT", "AL", "NO", "VC", "BI", "VB",
        "AO", "GE", "SV", "IM", "SP", "BO", "MO", "RE", "PR", "PC", "FE", "RA", "FC", "RN"},
    3: {"FI", "PO", "PT", "LU", "MS", "PI", "LI", "GR", "SI", "AR", "PG", "TR", "AN", "PU", "MC", "FM", "AP", "RM", "LT", "FR", "RI", "VT", "AQ", "TE", "PE", "CH"},
    4: {"NA", "SA", "CE", "AV", "BN", "CB", "IS", "BA", "FG", "BT", "TA", "BR", "LE", "PZ", "MT", "CS", "CZ", "KR", "VV", "RC"},
    5: {"PA", "CT", "ME", "SR", "RG", "AG", "CL", "EN", "TP", "CA", "SS", "NU", "OR", "SU"},
}  # fmt: skip
#: (up to kg, price per zone 1..6); above the last bracket, the last price plus a price per extra kg
TRANSPORT: list[tuple[Decimal, tuple[str, str, str, str, str, str]]] = [
    (Decimal(5), ("7.50", "8.50", "9.50", "11.00", "13.50", "19.00")),
    (Decimal(20), ("10.00", "11.50", "13.50", "16.00", "20.00", "29.00")),
    (Decimal(50), ("15.00", "18.00", "21.00", "26.00", "33.00", "46.00")),
    (Decimal(100), ("22.00", "27.00", "33.00", "41.00", "52.00", "74.00")),
]
EXTRA_KG = tuple(Decimal(x) for x in ("0.18", "0.22", "0.27", "0.34", "0.43", "0.62"))
VAT_TEXT = {
    "ordinario": "IVA 22%",
    "dichiarazione_intento": "Non imponibile art. 8, c. 1, lett. c), D.P.R. 633/1972 (dichiarazione d'intento)",
    "intra_ue": "Non imponibile art. 41 D.L. 331/1993 (cessione intracomunitaria)",
}


class PricingError(ValueError):
    """The line cannot be priced; the text says why, in Italian, for the person who approves."""


def r2(x: Decimal) -> Decimal:
    return x.quantize(CENT, ROUND_HALF_UP)


def zone_of(province: str) -> int:
    p = province.strip().upper()
    return next((z for z, ps in ZONES.items() if p in ps), 6)


def cascade(text: str) -> Decimal:
    """'40+10' -> 0.54, the factor left after a 40% and then a 10% discount."""
    factor = Decimal(1)
    for part in text.split("+"):
        pct = Decimal(part.strip().replace(",", "."))
        if not Decimal(0) <= pct < Decimal(100):
            raise PricingError(f"sconto non valido: {text}")
        factor *= (Decimal(100) - pct) / Decimal(100)
    return factor


def tier(item: Item, qty: Decimal) -> Decimal:
    """Quantity discount, percent: the highest step reached."""
    return max((pct for step, pct in item.tiers if qty >= step), default=Decimal(0))


def round_to_pack(item: Item, qty: Decimal) -> Decimal:
    """Up to the next pack, and to the line minimum. Never down."""
    pack = Decimal(max(1, item.pack))
    q = max(qty, Decimal(item.min_qty))
    return (q / pack).to_integral_value(ROUND_CEILING) * pack


@dataclass
class PricedLine:
    n: int
    sku: str
    desc: str
    qty_asked: str
    qty: str
    unit: str
    list_price: str
    price_per: int
    discount: str
    tier: str
    net: str  # per price_per units, 4 decimals
    total: str
    weight: str
    ships: str  # ISO date
    stock: bool
    notes: list[str] = field(default_factory=list)
    below_margin: bool = False


@dataclass
class Totals:
    goods: str
    handling: str
    transport: str
    taxable: str
    vat: str
    vat_rate: str
    vat_text: str
    total: str
    weight: str
    zone: int
    valid_until: str
    needs_manager: bool
    notes: list[str] = field(default_factory=list)  # printed on the quote
    internal: list[str] = field(default_factory=list)  # for us only

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def net_price(item: Item, customer: Customer | None, qty: Decimal) -> tuple[Decimal, str, Decimal]:
    """(net price per ``price_per`` units, cascade text, tier percent). Unknown customers pay the list price."""
    disc = customer.discounts.get(item.group, "0") if customer else "0"
    step = tier(item, qty)
    net = item.price * cascade(disc) * (Decimal(100) - step) / Decimal(100)
    return net.quantize(UNIT, ROUND_HALF_UP), disc, step


def price_line(
    n: int, item: Item, qty: Decimal, customer: Customer | None, today: date, wanted: str = "", taken: Decimal = Decimal(0)
) -> PricedLine:
    """``taken``: pieces of the same item that earlier lines of this quote already use up."""
    if not item.active:
        raise PricingError(f"{item.sku} è fuori produzione")
    if not qty.is_finite() or qty <= 0:
        raise PricingError("quantità non valida")
    if qty > MAX_QTY:
        raise PricingError("quantità oltre il limite di controllo")
    notes: list[str] = []
    q = round_to_pack(item, qty)
    if q != qty:
        why = f"minimo {item.min_qty}" if qty < item.min_qty else f"confezione da {item.pack}"
        notes.append(f"quantità portata da {fmt_qty(qty)} a {fmt_qty(q)} ({why})")
    net, disc, step = net_price(item, customer, q)
    total = r2(net * q / Decimal(item.price_per))
    free = max(Decimal(0), item.stock - taken)
    ships = add_workdays(today, 2 if free >= q else 2 + item.lead_days)
    if free < q:
        notes.append(
            f"disponibili {fmt_qty(free)}, il resto in {item.lead_days} giorni lavorativi"
            if free
            else f"non a magazzino: {item.lead_days} giorni lavorativi"
        )
    if wanted and ships.isoformat() > wanted:
        notes.append("non disponibile per la data richiesta")
    below = net / Decimal(item.price_per) < (item.cost / Decimal(item.price_per) * MIN_MARGIN)
    return PricedLine(
        n, item.sku, item.desc, f"{qty.normalize():f}", f"{q.normalize():f}", item.unit, f"{item.price:f}", item.price_per, disc, f"{step.normalize():f}", f"{net:f}",
        f"{total:f}", f"{(item.weight_kg * q).quantize(UNIT, ROUND_HALF_UP):f}", ships.isoformat(), free >= q, notes, below,
    )  # fmt: skip


def transport_cost(weight: Decimal, zone: int) -> Decimal:
    i = zone - 1
    for limit, prices in TRANSPORT:
        if weight <= limit:
            return Decimal(prices[i])
    last, prices = TRANSPORT[-1]
    extra = (weight - last).to_integral_value(ROUND_CEILING)
    return r2(Decimal(prices[i]) + extra * EXTRA_KG[i])


def totals(lines: list[PricedLine], items: dict[str, Item], customer: Customer | None, today: date) -> Totals:
    goods = sum((Decimal(x.total) for x in lines), Decimal(0))
    weight = sum((Decimal(x.weight) for x in lines), Decimal(0))
    zone = zone_of(customer.province) if customer else 6
    notes: list[str] = []
    internal: list[str] = []
    if customer is None:
        notes.append("prezzi di listino, trasporto da confermare")
        internal.append("cliente non riconosciuto: serve un responsabile")
    if any(x.below_margin for x in lines):
        internal.append("righe sotto il margine minimo: serve un responsabile")
    handling = HANDLING_FEE if lines and goods < MIN_ORDER else Decimal("0.00")
    if handling:
        notes.append(f"ordine sotto {fmt_eur(MIN_ORDER)}: contributo di gestione")
    transport = Decimal("0.00") if not lines or (goods >= FREE_TRANSPORT and zone != 6) else transport_cost(weight, zone)
    if lines and not transport:
        notes.append(f"porto franco sopra {fmt_eur(FREE_TRANSPORT)}")
    taxable = r2(goods + handling + transport)
    regime = customer.vat if customer else "ordinario"
    rate = VAT_RATE if regime == "ordinario" else Decimal(0)
    vat = r2(taxable * rate / Decimal(100))
    volatile = any(items[x.sku].volatile for x in lines)
    valid = today + timedelta(days=VALID_DAYS_VOLATILE if volatile else VALID_DAYS)
    if volatile:
        notes.append("validità ridotta: prezzi legati al rame")
    return Totals(
        f"{r2(goods):f}", f"{handling:f}", f"{transport:f}", f"{taxable:f}", f"{vat:f}", f"{rate:f}", VAT_TEXT[regime], f"{taxable + vat:f}",
        f"{weight.quantize(CENT, ROUND_HALF_UP):f}", zone, valid.isoformat(), any(x.below_margin for x in lines) or customer is None, notes, internal,
    )  # fmt: skip


def fmt_num(x: Decimal | str, places: int = 2) -> str:
    """Italian: 1234.5 -> '1.234,50'."""
    s = f"{Decimal(x):,.{places}f}"
    return s.replace(",", "\u0000").replace(".", ",").replace("\u0000", ".")


def fmt_eur(x: Decimal | str) -> str:
    return f"{fmt_num(x)} €"


def fmt_qty(x: Decimal | str) -> str:
    d = Decimal(x)
    s = f"{d:,f}" if d != d.to_integral_value() else f"{int(d):,d}"
    return s.replace(",", "\u0000").replace(".", ",").replace("\u0000", ".")


def fmt_unit_price(x: Decimal | str) -> str:
    """Four decimals only when they matter: 19,8450 but 2,40."""
    d = Decimal(x)
    return fmt_num(d, 2) if d == d.quantize(CENT) else fmt_num(d, 4)
