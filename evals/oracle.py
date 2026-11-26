# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""A second implementation of the price list, for checking only. It imports nothing from quotedesk: it reads the two data files and
the rules as docs/DESIGN.md states them, in exact fractions, and takes items and quantities from the truth, not from the product.

    python evals/oracle.py C001 VTE-08035-8Z=500 DAD-08-Z=200
"""

from __future__ import annotations

import json
import sys
from fractions import Fraction as F
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data"
NORTH_EAST = "BL PD RO TV VE VI VR"
NORTH = "AL AO AT BG BI BO BS BZ CN CO CR FC FE GE GO IM LC LO MB MI MN MO NO PC PN PR PV RA RE RN SO SP SV TN TO TS UD VA VB VC"
CENTRE = "AN AP AQ AR CH FI FM FR GR LI LT LU MC MS PE PG PI PO PT PU RI RM SI TE TR VT"
SOUTH = "AV BA BN BR BT CB CE CS CZ FG IS KR LE MT NA PZ RC SA TA VV"
ISLANDS = "AG CA CL CT EN ME NU OR PA RG SR SS SU TP"
AREAS = [NORTH_EAST, NORTH, CENTRE, SOUTH, ISLANDS]  # anything else is abroad: the sixth column
BRACKETS = {5: "7.5 8.5 9.5 11 13.5 19", 20: "10 11.5 13.5 16 20 29", 50: "15 18 21 26 33 46", 100: "22 27 33 41 52 74"}
PER_KG_OVER_100 = "0.18 0.22 0.27 0.34 0.43 0.62"


def up_half(x: F, places: int) -> F:
    scale = F(10) ** places
    return F((x * scale + F(1, 2)).__floor__()) / scale


def price(lines: list[tuple[str, str]], customer_id: str | None) -> dict[str, str]:
    items = {}
    for row in (DATA / "catalogue.jsonl").read_text(encoding="utf-8").splitlines():
        it = json.loads(row)
        items[it["sku"]] = it
    customers = {c["id"]: c for c in json.loads((DATA / "customers.json").read_text(encoding="utf-8"))}
    who = customers.get(customer_id or "")
    goods, kilos = F(0), F(0)
    for sku, qty in lines:
        it = items[sku]
        wanted = max(F(qty), F(it["min_qty"]))
        packs = wanted / it["pack"]
        whole = packs.__ceil__() * F(it["pack"])
        unit = F(it["price"])
        chain = (who["discounts"].get(it["group"], "0") if who else "0").replace(",", ".").split("+")
        for d in chain:
            unit -= unit * F(d) / 100
        reached = [F(p) for step, p in it["tiers"] if whole >= step]
        unit -= unit * (max(reached) if reached else 0) / 100
        goods += up_half(up_half(unit, 4) * whole / it["price_per"], 2)
        kilos += up_half(F(it["weight_kg"]) * whole, 4)
    area = next((i for i, a in enumerate(AREAS) if who and who["province"].upper() in a.split()), 5)
    fee = F(12) if goods < 150 else F(0)
    if goods >= 500 and area != 5:
        freight = F(0)
    else:
        step = next((b for b in sorted(BRACKETS) if kilos <= b), None)
        if step is not None:
            freight = F(BRACKETS[step].split()[area])
        else:
            freight = up_half(F(BRACKETS[100].split()[area]) + (kilos - 100).__ceil__() * F(PER_KG_OVER_100.split()[area]), 2)
    taxable = goods + fee + freight
    vat = F(0) if who and who["vat"] != "ordinario" else up_half(taxable * 22 / 100, 2)
    return {
        k: f"{float(v):.2f}"
        for k, v in (
            ("goods", goods),
            ("handling", fee),
            ("transport", freight),
            ("taxable", taxable),
            ("vat", vat),
            ("total", taxable + vat),
        )
    }


if __name__ == "__main__":
    print(json.dumps(price([tuple(x.split("=", 1)) for x in sys.argv[2:]], sys.argv[1]), indent=1))  # type: ignore[misc]
